#!/bin/bash

echo "Deploy to Oracle Cloud Free Tier"
echo "================================"
echo ""
echo "1. Sign up at: https://signup.cloud.oracle.com/"
echo "   - Use real info (they verify)"
echo "   - Credit card required but NOT charged"
echo ""
echo "2. Create Always Free ARM VM:"
echo "   - Shape: VM.Standard.A1.Flex"
echo "   - OCPU: 1"
echo "   - RAM: 6 GB"
echo "   - Ubuntu 22.04"
echo ""
echo "3. SSH to instance and setup:"
echo "   Copy setup-on-oracle.sh to the server, export TIMESCALE_PASSWORD, MSSQL_PASSWORD and INTERNAL_API_KEY, then run: bash setup-on-oracle.sh"

cat > setup-on-oracle.sh << 'EOF'
#!/bin/bash
if [ -z "${TIMESCALE_PASSWORD//[[:space:]]/}" ]; then echo "Set TIMESCALE_PASSWORD" >&2; exit 1; fi
export TIMESCALE_PASSWORD
if [ -z "${MSSQL_PASSWORD//[[:space:]]/}" ]; then echo "Set MSSQL_PASSWORD" >&2; exit 1; fi
export MSSQL_PASSWORD
if [ -z "${INTERNAL_API_KEY//[[:space:]]/}" ]; then echo "Set INTERNAL_API_KEY" >&2; exit 1; fi
export INTERNAL_API_KEY
# Update system
sudo apt update && sudo apt upgrade -y

# Install Node.js 18
curl -fsSL https://deb.nodesource.com/setup_18.x | sudo -E env -u TIMESCALE_PASSWORD -u MSSQL_PASSWORD -u INTERNAL_API_KEY bash -
sudo apt-get install -y nodejs

# Install PM2
sudo npm install -g pm2

# Clone your repo
git clone https://github.com/yourusername/munbon2-backend.git
cd munbon2-backend/services/sensor-data

# Install dependencies
npm install

# Setup environment
umask 077
rm -f .env
cat > .env << ENVFILE
TIMESCALE_HOST=your-timescale-host
TIMESCALE_PORT=5433
TIMESCALE_DB=sensor_data
TIMESCALE_USER=postgres
TIMESCALE_PASSWORD=${TIMESCALE_PASSWORD}

MSSQL_HOST=moonup.hopto.org
MSSQL_PORT=1433
MSSQL_DB=db_scada
MSSQL_USER=sa
MSSQL_PASSWORD=${MSSQL_PASSWORD}

INTERNAL_API_KEY=${INTERNAL_API_KEY}
PORT=3000
ENVFILE

# Start with PM2
pm2 start src/unified-api.js --name unified-api
pm2 save
pm2 startup

# Open firewall
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 3000 -j ACCEPT
sudo netfilter-persistent save
EOF

echo ""
echo "4. Update Lambda to use: http://your-oracle-ip:3000"
echo "   No more tunnel needed!"