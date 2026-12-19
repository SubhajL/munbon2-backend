const { getSmartfarmProcesses } = require('./dist/build-smartfarm-config');

module.exports = {
  apps: getSmartfarmProcesses(),
};
