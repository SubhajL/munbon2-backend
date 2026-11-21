# Quick Fix for GitHub Actions Deployment

## The workflow is failing because GitHub Secrets are missing!

### Step 1: Open GitHub Secrets Page
Click this link: https://github.com/SubhajL/munbon2-backend/settings/secrets/actions

### Step 2: Add These 3 Secrets

Click "New repository secret" for each:

#### Secret 1: EC2_HOST
- **Name:** EC2_HOST
- Set the value to the approved EC2 hostname.

#### Secret 2: EC2_USER
- **Name:** EC2_USER
- Set the value to `ubuntu`.

#### Secret 3: EC2_SSH_KEY
- **Name:** EC2_SSH_KEY
- Retrieve the authorized replacement deployment key from the approved secret store. Paste the complete key into the Value field.

### Step 3: Trigger Deployment Again

After adding all 3 secrets:

1. Go to: https://github.com/SubhajL/munbon2-backend/actions
2. Click on "Deploy to EC2 with Docker" workflow
3. Click "Run workflow" button
4. Select "main" branch
5. Click green "Run workflow" button

### Alternative: Manual Deploy Right Now

For an authorized manual deployment, set `DEPLOY_HOST` to the approved EC2 hostname and `DEPLOY_KEY_PATH` to the protected local file containing the authorized replacement key.

```bash
ssh -i "${DEPLOY_KEY_PATH:?set the approved key path}" "ubuntu@${DEPLOY_HOST:?set the approved host}"

# Then run:
cd munbon2-backend && git pull && cp .env.ec2 .env && docker-compose -f docker-compose.ec2-consolidated.yml up -d --build
```