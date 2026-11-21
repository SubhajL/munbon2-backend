"""Local source guard for the deploy-key setup guides."""

from pathlib import Path
import re

import pytest


ROOT = Path(__file__).resolve().parents[2]
EXPECTED_HEADINGS = {
    'docs/GITHUB_SECRETS_MANUAL_SETUP.md': (
        '# GitHub Secrets Manual Setup',
        '## Step 1: Go to GitHub Secrets Page',
        '## Step 2: Add EC2_HOST Secret',
        '## Step 3: Add EC2_USER Secret',
        '## Step 4: Add EC2_SSH_KEY Secret',
        '## Step 5: Verify',
        '## Step 6: Test Deployment',
    ),
    'docs/QUICK_FIX_GITHUB_SECRETS.md': (
        '# Quick Fix for GitHub Actions Deployment',
        '## The workflow is failing because GitHub Secrets are missing!',
        '### Step 1: Open GitHub Secrets Page',
        '### Step 2: Add These 3 Secrets',
        '#### Secret 1: EC2_HOST',
        '#### Secret 2: EC2_USER',
        '#### Secret 3: EC2_SSH_KEY',
        '### Step 3: Trigger Deployment Again',
        '### Alternative: Manual Deploy Right Now',
        '# Then run:',
    ),
}


@pytest.mark.parametrize("path", EXPECTED_HEADINGS)
def test_setup_guides_contain_no_private_key_block(path: str) -> None:
    text = (ROOT / path).read_text()
    lines = text.splitlines()
    headers = tuple(line for line in lines if re.match(r"^#{1,6}\s", line))
    if headers != EXPECTED_HEADINGS[path]:
        pytest.fail(f"{path} changed setup headings", pytrace=False)

    boundaries = re.compile(
        r"-----(?:BEGIN|END) [A-Z0-9 ]*PRIVATE KEY-----", re.IGNORECASE
    )
    encoded_line = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")
    violations = []
    for number, line in enumerate(lines, 1):
        if boundaries.search(line):
            violations.append(f"key boundary at line {number}")
        if encoded_line.fullmatch(line.strip()):
            violations.append(f"encoded body at line {number}")
    if violations:
        pytest.fail(f"{path}: {', '.join(violations)}", pytrace=False)

    if "authorized replacement deployment key" not in text or "approved secret store" not in text:
        pytest.fail(f"{path} must direct operators to the replacement key", pytrace=False)
    if "everything below" in text.lower() or "git push origin main" in text:
        pytest.fail(f"{path} has stale setup or deployment instructions", pytrace=False)
    if path.endswith("QUICK_FIX_GITHUB_SECRETS.md"):
        command = next((line for line in lines if line.startswith("ssh ")), "")
        if '"${DEPLOY_KEY_PATH:' not in command or '"ubuntu@${DEPLOY_HOST:' not in command:
            pytest.fail(f"{path} must require the approved local deploy settings", pytrace=False)
