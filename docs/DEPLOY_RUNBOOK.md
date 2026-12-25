# QAnalysis AWS Console & GitHub Settings Runbook

Everything in the repository is already configured for a **100% AWS**, **under $80 / 6-month** deployment (`t4g.micro` 24/7, `us-east-1`, account `213121798519`). Below are **only** the steps you must click/run in the AWS Console (or CloudShell) and GitHub Settings.

---

## 1. Billing Budget Alert (2 minutes)
AWS Console → **Billing and Cost Management → Budgets → Create budget**:
- Monthly cost budget: **$12/mo** with email alerts at 80% and 100%.

## 2. Create S3 Bucket & Lifecycle Rule (2 minutes)
AWS Console → **S3 (`us-east-1`) → Create bucket**:
- Name: `qanalyser-temp-213121798519` (Block all public access: **ON**, Versioning: **Disabled**).
- Open **AWS CloudShell (`>_`)** in the top bar, or apply after Step 4 clones the repo:
  ```bash
  aws s3api put-bucket-lifecycle-configuration \
    --bucket qanalyser-temp-213121798519 \
    --lifecycle-configuration file:///opt/qanalyser/deploy/aws/s3-lifecycle.json
  ```

## 3. Create EC2 IAM Role (`qanalyser-ec2-role`) (2 minutes)
IAM → **Roles → Create role → AWS service → EC2**:
1. Attach managed policy: **`AmazonSSMManagedInstanceCore`**.
2. Add inline policy **`qanalyser-s3-temp-only`**:
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:ListBucketMultipartUploads"],
      "Resource": "arn:aws:s3:::qanalyser-temp-213121798519"
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject", "s3:PutObject", "s3:DeleteObject",
        "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"
      ],
      "Resource": [
        "arn:aws:s3:::qanalyser-temp-213121798519/raw/*",
        "arn:aws:s3:::qanalyser-temp-213121798519/clean/*",
        "arn:aws:s3:::qanalyser-temp-213121798519/artifacts/*"
      ]
    }
  ]
}
```

## 4. Launch EC2 `t4g.micro` + Elastic IP + One-Time Bootstrap (5 minutes)
1. **EC2 (`us-east-1`) → Launch instance:**
   - Name: `qanalyser-engine`
   - Image: **Ubuntu Server 24.04 LTS (HVM)** — **64-bit (Arm)**
   - Instance type: **`t4g.micro`** (2 vCPU, 1 GiB RAM)
   - Key pair: **Proceed without a key pair**
   - Security group inbound rules (**ONLY**): TCP `80`, TCP `443`, UDP `443` from `0.0.0.0/0` (NO port `8000` or `22`)
   - Storage: `1 × 20 GiB gp3`
   - Advanced details → IAM instance profile: **`qanalyser-ec2-role`**
   - Save the **Instance ID** (`i-0...`).
2. **Elastic IPs → Allocate → Associate** with `qanalyser-engine`. Save `<ELASTIC_IP>`.
3. **EC2 → Connect → Session Manager → Connect** and run:
```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2 git ca-certificates curl
sudo systemctl enable --now docker && sudo usermod -aG docker ubuntu
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
sudo mkdir -p /var/lib/qanalysis-spill /var/lib/qanalysis-data /opt/qanalyser
sudo chown -R 10001:10001 /var/lib/qanalysis-spill /var/lib/qanalysis-data
sudo chown ubuntu:ubuntu /opt/qanalyser
git clone https://github.com/jganeshsetty/QAnalyser.git /opt/qanalyser

aws s3api put-bucket-lifecycle-configuration \
  --bucket qanalyser-temp-213121798519 \
  --lifecycle-configuration file:///opt/qanalyser/deploy/aws/s3-lifecycle.json || true

cp /opt/qanalyser/deploy/aws/.env.aws.example /opt/qanalyser/deploy/aws/.env.aws
chmod 600 /opt/qanalyser/deploy/aws/.env.aws
echo "Replace ENGINE_DOMAIN, ALLOWED_ORIGINS, and PII_HASH_SALT_SECRET in /opt/qanalyser/deploy/aws/.env.aws"
openssl rand -hex 32
```
*(Run `aws s3api put-bucket-lifecycle-configuration` in CloudShell if `aws` CLI is not installed on Ubuntu.)*

## 5. Connect AWS Amplify Frontend (3 minutes)
1. **Amplify → Create new app → GitHub** → `jganeshsetty/QAnalyser` → branch `main` (auto-detects [amplify.yml](../amplify.yml)).
2. Add Environment Variable: **`VITE_API_BASE_URL`** = `https://<ELASTIC_IP>.sslip.io` (no trailing slash).
3. Deploy and copy your exact **`https://<branch>.<app-id>.amplifyapp.com`** URL.
4. **Hosting → Rewrites and redirects** → add SPA rule:
   - Source: `</^[^.]+$|\.(?!(css|gif|ico|jpg|js|png|txt|svg|woff|woff2|ttf|map|json|webp)$)([^.]+$)/>`
   - Target: `/index.html`, Type: `200 (Rewrite)`.
5. Put that Amplify URL in:
   - `ALLOWED_ORIGINS=` inside `/opt/qanalyser/deploy/aws/.env.aws` on EC2 (and set `ENGINE_DOMAIN=<ELASTIC_IP>.sslip.io` and `PII_HASH_SALT_SECRET=<64-hex>`).
   - `AllowedOrigins` in `deploy/aws/s3-cors.json`, then apply in CloudShell:
     ```bash
     aws s3api put-bucket-cors \
       --bucket qanalyser-temp-213121798519 \
       --cors-configuration file://s3-cors.json
     ```

## 6. Connect GitHub Actions CD (OIDC + SSM, 3 minutes)
1. **IAM → Identity providers → Add provider → OpenID Connect:**
   - URL: `https://token.actions.githubusercontent.com`, Audience: `sts.amazonaws.com`.
2. **IAM → Roles → Create role → Web identity (`github-actions-qanalyser-deploy`):**
   - Trust policy:
     ```json
     {
       "Version": "2012-10-17",
       "Statement": [{
         "Effect": "Allow",
         "Principal": { "Federated": "arn:aws:iam::213121798519:oidc-provider/token.actions.githubusercontent.com" },
         "Action": "sts:AssumeRoleWithWebIdentity",
         "Condition": {
           "StringEquals": {
             "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
             "token.actions.githubusercontent.com:sub": "repo:jganeshsetty/QAnalyser:ref:refs/heads/main"
           }
         }
       }]
     }
     ```
   - Inline policy (replace `<INSTANCE_ID>`):
     ```json
     {
       "Version": "2012-10-17",
       "Statement": [
         {
           "Effect": "Allow",
           "Action": "ssm:SendCommand",
           "Resource": [
             "arn:aws:ec2:us-east-1:213121798519:instance/<INSTANCE_ID>",
             "arn:aws:ssm:us-east-1::document/AWS-RunShellScript"
           ]
         },
         {
           "Effect": "Allow",
           "Action": ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"],
           "Resource": "*"
         }
       ]
     }
     ```
3. **GitHub → `jganeshsetty/QAnalyser` → Settings → Secrets and variables → Actions:**
   - `AWS_DEPLOY_ROLE_ARN` = `arn:aws:iam::213121798519:role/github-actions-qanalyser-deploy`
   - `AWS_EC2_INSTANCE_ID` = `i-0...`
4. Push to `main` (or trigger **Actions → QAnalysis AWS CI/CD → Run workflow**). Verify `https://<ELASTIC_IP>.sslip.io/api/health` returns `"status": "ok"` and `"storageMode": "s3"`.

---

## Honest Note on the 5 AWS Bonus Credit Activities
QAnalysis's real under-$80 production stack **automatically claims Amplify (+$20)** when you complete Step 5. The remaining 4 activities are intentionally **not** wired into this core stack because:
- **RDS / Aurora:** Always-on RDS (`~$11.68/mo` + storage) would break the **<$80 / 6-month** budget; SQLite WAL on EBS costs `$0/mo`.
- **Lambda:** DuckDB out-of-core jobs require long-running disk access on EC2, not Lambda.
- **DynamoDB / Bedrock Playground:** Not needed by the current tested SQLite + 0-token deterministic planner stack (AWS specifically tracks Bedrock Playground interaction separately).
