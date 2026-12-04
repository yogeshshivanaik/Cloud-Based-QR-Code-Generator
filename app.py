"""Cloud QR Studio (Flask + Cloudinary / AWS S3 / local)."""
import io, os, re, uuid, json
from datetime import datetime, timezone
import boto3, cloudinary, cloudinary.api, cloudinary.exceptions, cloudinary.uploader, cloudinary.utils, qrcode
from botocore.exceptions import BotoCoreError, ClientError
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, send_from_directory
from PIL import Image, ImageDraw, ImageFont
from qrcode.image.styledpil import StyledPilImage
from qrcode.image.styles import moduledrawers as md, colormasks as cm

load_dotenv()
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
PREFIX, MAX_LEN = "qrcodes/", 1000
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
SHAPES = {"square": md.SquareModuleDrawer, "rounded": md.RoundedModuleDrawer, "circle": md.CircleModuleDrawer,
          "gapped": md.GappedSquareModuleDrawer, "vertical": md.VerticalBarsDrawer, "horizontal": md.HorizontalBarsDrawer}
MASKS = {"radial": cm.RadialGradiantColorMask, "square": cm.SquareGradiantColorMask,
         "horizontal": cm.HorizontalGradiantColorMask, "vertical": cm.VerticalGradiantColorMask}
EC = {"L": 1, "M": 0, "Q": 3, "H": 2}  # qrcode constants
rgb = lambda h: tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
now = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")


class S3Storage:
    def __init__(self, bucket, region):
        self.bucket, self.s3 = bucket, boto3.client("s3", region_name=region)
    def save(self, key, data, meta):
        self.s3.put_object(Bucket=self.bucket, Key=PREFIX + key, Body=data, ContentType="image/png", Metadata=meta)
    def url(self, key):
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": PREFIX + key}, ExpiresIn=3600)
    def list(self):
        items = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=PREFIX).get("Contents", [])
        items = sorted((o for o in items if o["Key"] != PREFIX), key=lambda o: o["LastModified"], reverse=True)[:60]
        return [(o["Key"][len(PREFIX):], self.s3.head_object(Bucket=self.bucket, Key=o["Key"])["Metadata"]) for o in items]
    def setmeta(self, key, meta):
        k = PREFIX + key
        self.s3.copy_object(Bucket=self.bucket, Key=k, CopySource={"Bucket": self.bucket, "Key": k},
                            Metadata=meta, MetadataDirective="REPLACE", ContentType="image/png")
    def delete(self, key):
        self.s3.delete_object(Bucket=self.bucket, Key=PREFIX + key)


class CloudinaryStorage:
    def __init__(self):
        cloudinary.config(cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"), api_key=os.getenv("CLOUDINARY_API_KEY"),
                          api_secret=os.getenv("CLOUDINARY_API_SECRET"), secure=True)
    def save(self, key, data, meta):
        cloudinary.uploader.upload(data, public_id=PREFIX + key[:-4], resource_type="image", overwrite=True, context=meta)
    def url(self, key):
        return cloudinary.utils.cloudinary_url(PREFIX + key, secure=True)[0]
    def list(self):
        res = cloudinary.api.resources(type="upload", prefix=PREFIX, max_results=60, context=True)
        rows = sorted(res.get("resources", []), key=lambda r: r["created_at"], reverse=True)
        return [(r["public_id"][len(PREFIX):] + ".png", (r.get("context") or {}).get("custom", {})) for r in rows]
    def setmeta(self, key, meta):
        cloudinary.uploader.add_context(meta, [PREFIX + key[:-4]])
    def delete(self, key):
        cloudinary.uploader.destroy(PREFIX + key[:-4])


class LocalStorage:
    def __init__(self, folder="storage"):
        self.folder = os.path.abspath(folder); os.makedirs(self.folder, exist_ok=True)
        self.mf = os.path.join(self.folder, "meta.json")
    def _m(self):
        return json.load(open(self.mf)) if os.path.exists(self.mf) else {}
    def save(self, key, data, meta):
        open(os.path.join(self.folder, key), "wb").write(data)
        m = self._m(); m[key] = meta; json.dump(m, open(self.mf, "w"))
    def url(self, key):
        return f"/local/{key}"
    def list(self):
        m = self._m(); fs = [f for f in os.listdir(self.folder) if f.endswith(".png")]
        fs.sort(key=lambda f: os.path.getmtime(os.path.join(self.folder, f)), reverse=True)
        return [(f, m.get(f, {})) for f in fs[:60]]
    def setmeta(self, key, meta):
        m = self._m(); m.setdefault(key, {}).update(meta); json.dump(m, open(self.mf, "w"))
    def delete(self, key):
        os.remove(os.path.join(self.folder, key))


if os.getenv("CLOUDINARY_CLOUD_NAME"):
    storage, MODE = CloudinaryStorage(), "Cloudinary Cloud"
elif os.getenv("S3_BUCKET"):
    storage, MODE = S3Storage(os.getenv("S3_BUCKET"), os.getenv("AWS_REGION", "us-east-1")), "AWS S3"
else:
    storage, MODE = LocalStorage(), "Local (test mode)"
ERRS = (BotoCoreError, ClientError, cloudinary.exceptions.Error, OSError)
valid_key = lambda k: re.fullmatch(r"[0-9a-f]{32}\.png", k) is not None


def payload(f):
    g = lambda k: (f.get(k) or "").strip()
    t = g("type")
    if t == "wifi":
        esc = lambda s: re.sub(r'([\\;,:"])', r"\\\1", s)
        return f"WIFI:T:{g('enc') or 'WPA'};S:{esc(g('ssid'))};P:{esc(g('password'))};H:{'true' if g('hidden') == '1' else 'false'};;"
    if t == "email": return f"mailto:{g('data')}"
    if t == "phone": return f"tel:{g('data')}"
    if t == "upi": return f"upi://pay?pa={g('data')}&pn={g('name')}" + (f"&am={g('amount')}" if g("amount") else "") + "&cu=INR"
    return g("data")


def build(f, logo):
    text = payload(f)
    if not text or text.endswith(":") or (f.get("type") == "wifi" and not f.get("ssid")):
        raise ValueError("Please fill in the required fields.")
    if len(text) > MAX_LEN: raise ValueError(f"Input too long (max {MAX_LEN} characters).")
    fill, fill2, back = f.get("fill", "#000000"), f.get("fill2", "#4f46e5"), f.get("back", "#ffffff")
    if not all(COLOR_RE.match(c) for c in (fill, fill2, back)): raise ValueError("Invalid color value.")
    ec = EC.get(f.get("ec", "M"), 0)
    if logo: ec = EC["H"]
    qr = qrcode.QRCode(error_correction=ec, box_size=int(min(max(int(f.get("size", 10)), 6), 20)),
                       border=int(min(max(int(f.get("border", 4)), 0), 10)))
    qr.add_data(text); qr.make(fit=True)
    mode = f.get("color_mode", "solid")
    mask = MASKS[mode](back_color=rgb(back), center_color=rgb(fill), edge_color=rgb(fill2)) if mode in MASKS \
        else cm.SolidFillColorMask(back_color=rgb(back), front_color=rgb(fill))
    kw = {"module_drawer": SHAPES.get(f.get("shape"), md.SquareModuleDrawer)(), "color_mask": mask}
    if logo: kw["embeded_image"] = Image.open(logo).convert("RGBA")
    img = qr.make_image(image_factory=StyledPilImage, **kw).convert("RGB")
    cap = (f.get("caption") or "").strip()[:40]
    if cap:  # caption bar under the QR
        bar = Image.new("RGB", (img.width, 56), rgb(back)); d = ImageDraw.Draw(bar)
        try: font = ImageFont.load_default(size=26)
        except TypeError: font = ImageFont.load_default()
        w = d.textlength(cap, font=font); d.text(((img.width - w) / 2, 12), cap, fill=rgb(fill), font=font)
        out = Image.new("RGB", (img.width, img.height + 56)); out.paste(img, (0, 0)); out.paste(bar, (0, img.height)); img = out
    buf = io.BytesIO(); img.save(buf, "PNG")
    meta = {"created": now(), "kind": f.get("type", "url"), "content": text[:300], "shape": f.get("shape", "square"),
            "liked": "0", "caption": cap, "title": (f.get("title") or "").strip()[:60]}
    return buf.getvalue(), meta


@app.route("/")
def index(): return render_template("index.html", mode=MODE)


@app.post("/api/generate")
def generate():
    try:
        data, meta = build(request.form, request.files.get("logo"))
    except (ValueError, KeyError, OSError) as e:
        return jsonify(error=str(e) if isinstance(e, ValueError) else "Could not process the input or logo image."), 400
    key = f"{uuid.uuid4().hex}.png"
    try:
        storage.save(key, data, meta)
        return jsonify(id=key, url=storage.url(key), storage=MODE, **meta)
    except ERRS as e:
        app.logger.error("Storage error: %s", e)
        return jsonify(error="Could not save to cloud storage. Check your cloud settings in .env."), 502


@app.get("/api/codes")
def codes():
    try:
        return jsonify([{"id": k, "url": storage.url(k), **m} for k, m in storage.list()])
    except ERRS as e:
        app.logger.error("Storage error: %s", e)
        return jsonify(error="Could not list stored codes."), 502


@app.post("/api/codes/<key>/like")
def like(key):
    if not valid_key(key): return jsonify(error="Invalid id."), 400
    liked = "1" if (request.get_json(silent=True) or {}).get("liked") else "0"
    try:
        storage.setmeta(key, {"liked": liked}); return jsonify(ok=True, liked=liked)
    except ERRS: return jsonify(error="Like failed."), 502


@app.delete("/api/codes/<key>")
def delete(key):
    if not valid_key(key): return jsonify(error="Invalid id."), 400
    try:
        storage.delete(key); return jsonify(ok=True)
    except ERRS: return jsonify(error="Delete failed."), 502


@app.route("/local/<key>")
def local_file(key):
    if not isinstance(storage, LocalStorage) or not valid_key(key): return "Not found", 404
    return send_from_directory(storage.folder, key)


@app.get("/health")
def health(): return jsonify(status="ok", storage=MODE)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=True)
