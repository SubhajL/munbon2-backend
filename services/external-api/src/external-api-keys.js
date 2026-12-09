const KEY_LIST_PATTERN = /^[0-9A-Za-z._~+\/=-]+(,[0-9A-Za-z._~+\/=-]+)*$/;

const requireExternalApiKeys = (keyList) => {
  if (typeof keyList !== 'string' || !KEY_LIST_PATTERN.test(keyList)) {
    throw new Error('EXTERNAL_API_KEYS env var is required: comma-separated keys using only A-Z a-z 0-9 . _ ~ + / = -');
  }
  return new Set(keyList.split(','));
};

module.exports = { requireExternalApiKeys };
