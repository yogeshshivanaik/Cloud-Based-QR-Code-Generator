# Cloud QR Studio

Flask web app that generates QR codes from user input and stores them in **AWS S3**.
Shows a gallery of saved codes (via presigned URLs), with download and delete.

## Architecture
Browser → Flask API (`/api/generate`) → `qrcode` (PNG in memory) → **S3 bucket** (`qrcodes/<uuid>.png`)
→ presigned URL (1 hour) returned to browser. Bucket stays private.

## 1. Run locally (no AWS needed)
```bash
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```
Open http://localhost:5000 — with no `S3_BUCKET` set, files go to `./storage` (test mode).

## 2. Set up AWS S3
1. AWS Console → **S3 → Create bucket** (e.g. `my-qr-bucket-123`), keep "Block all public access" ON.
2. **IAM → Users → Create user** → attach this policy (replace bucket name):
```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject", "s3:ListBucket"],
    "Resource": ["arn:aws:s3:::my-qr-bucket-123", "arn:aws:s3:::my-qr-bucket-123/*"]
  }]
}
```
3. Create an access key for that user.
4. `cp .env.example .env` and fill in bucket, region, and keys.
5. Restart: `python app.py` — the badge now shows **AWS S3**.

## 3. Deploy to the cloud (Docker)
```bash
docker build -t qr-cloud .
docker run -p 8080:8080 --env-file .env qr-cloud
```
Deploy the image to AWS App Runner / ECS / Elastic Beanstalk / Render / Google Cloud Run.
On AWS, prefer attaching an IAM role to the service instead of access keys.

## API
| Method | Path | Description |
|---|---|---|
| POST | `/api/generate` | multipart form (type, data, shape, color_mode, logo…) → `{id, url, created…}` |
| GET | `/api/codes` | List latest 30 saved codes |
| DELETE | `/api/codes/<id>` | Delete a code |
| GET | `/health` | Health check |

| POST | `/api/codes/<id>/like` | `{liked: true/false}` |

## Features
URL/Text/Wi-Fi/Email/Phone/UPI types, 6 dot shapes, 4 gradient styles, center logo, caption, error-correction/size/border,
like, search, PNG/JPG download, exact created time + link per code, copy link, delete.
Your `.env` (Cloudinary) is already included — just run `python app.py`. Never commit `.env`.
