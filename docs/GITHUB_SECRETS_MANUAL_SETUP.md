# GitHub Secrets Manual Setup

## Step 1: Go to GitHub Secrets Page
Open this link in your browser:
https://github.com/SubhajL/munbon2-backend/settings/secrets/actions

## Step 2: Add EC2_HOST Secret
1. Click "New repository secret"
2. Name: `EC2_HOST`
3. Value: `<EC2_HOST>`
4. Click "Add secret"

## Step 3: Add EC2_USER Secret
1. Click "New repository secret"
2. Name: `EC2_USER`
3. Value: `ubuntu`
4. Click "Add secret"

## Step 4: Add EC2_SSH_KEY Secret
1. Click "New repository secret"
2. Name: `EC2_SSH_KEY`
3. Retrieve the authorized replacement deployment key from the approved secret store. Paste the complete key into the Value field.

4. Click "Add secret"

## Step 5: Verify
After adding all three secrets, you should see:
- EC2_HOST
- EC2_USER  
- EC2_SSH_KEY

Listed in your repository secrets.

## Step 6: Test Deployment
Use the project's approved release procedure to run the deployment test after the replacement key has been authorized.

Then monitor at: https://github.com/SubhajL/munbon2-backend/actions