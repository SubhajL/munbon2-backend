const OUTCOME_STATUS = Object.freeze({
  PROCESSED: 'processed',
  IGNORED: 'ignored',
  RETRYABLE_FAILED: 'retryable_failed',
  HELD: 'held'
});

const OUTCOME_CODES = Object.freeze({
  OK: 'OK',
  NO_ACTION_REQUIRED: 'NO_ACTION_REQUIRED',
  VALVE_COMMAND_EXECUTED: 'VALVE_COMMAND_EXECUTED',
  VALVE_COMMANDS_DISABLED: 'VALVE_COMMANDS_DISABLED',
  INVALID_TIMESTAMP: 'INVALID_TIMESTAMP',
  STALE_READING: 'STALE_READING',
  INVALID_SENSOR_VALUE: 'INVALID_SENSOR_VALUE',
  SENSOR_UNMAPPED: 'SENSOR_UNMAPPED',
  THRESHOLDS_MISSING: 'THRESHOLDS_MISSING',
  TRANSIENT_DB_ERROR: 'TRANSIENT_DB_ERROR',
  INVALID_HANDLER_OUTCOME: 'INVALID_HANDLER_OUTCOME',
  PRE_SEND_VALIDATION_FAILED: 'PRE_SEND_VALIDATION_FAILED',
  VALVE_COMMAND_UNCERTAIN: 'VALVE_COMMAND_UNCERTAIN',
  POST_SEND_BOOKKEEPING_FAILED: 'POST_SEND_BOOKKEEPING_FAILED',
  UNRESOLVED_IN_FLIGHT_RESTART: 'UNRESOLVED_IN_FLIGHT_RESTART'
});

const VALID_OUTCOME_STATUSES = new Set(Object.values(OUTCOME_STATUS));

class ValveCommandDisabledError extends Error {
  constructor(message = 'Valve commands are disabled (SMARTFARM_ALLOW_VALVE_COMMANDS=false)') {
    super(message);
    this.name = 'ValveCommandDisabledError';
    this.code = OUTCOME_CODES.VALVE_COMMANDS_DISABLED;
    this.retryable = false;
    this.remoteAttempted = false;
  }
}

class ValveCommandUncertainError extends Error {
  constructor(cause = null, message = 'Valve command outcome is uncertain after remote query invocation') {
    super(message);
    this.name = 'ValveCommandUncertainError';
    this.code = OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN;
    this.retryable = false;
    this.remoteAttempted = true;
    this.causeCode = cause && typeof cause.code === 'string' ? cause.code : null;
  }
}

class PostSendBookkeepingError extends Error {
  constructor(cause = null, remoteResult = null, message = 'Remote valve command succeeded but local bookkeeping failed') {
    super(message);
    this.name = 'PostSendBookkeepingError';
    this.code = OUTCOME_CODES.POST_SEND_BOOKKEEPING_FAILED;
    this.retryable = false;
    this.remoteAttempted = true;
    this.remoteExecuted = true;
    this.remoteResult = remoteResult;
    this.causeCode = cause && typeof cause.code === 'string' ? cause.code : null;
  }
}

class PreSendValidationError extends Error {
  constructor(message, code = OUTCOME_CODES.PRE_SEND_VALIDATION_FAILED) {
    super(message);
    this.name = 'PreSendValidationError';
    this.code = code;
    this.retryable = false;
    this.remoteAttempted = false;
  }
}

function makeOutcome(status, code, extra = {}) {
  return {
    status,
    code,
    ...extra
  };
}

function processedOutcome(code = OUTCOME_CODES.OK, extra = {}) {
  return makeOutcome(OUTCOME_STATUS.PROCESSED, code, extra);
}

function ignoredOutcome(code, extra = {}) {
  return makeOutcome(OUTCOME_STATUS.IGNORED, code, extra);
}

function retryableFailedOutcome(code = OUTCOME_CODES.TRANSIENT_DB_ERROR, extra = {}) {
  return makeOutcome(OUTCOME_STATUS.RETRYABLE_FAILED, code, extra);
}

function heldOutcome(code = OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN, extra = {}) {
  return makeOutcome(OUTCOME_STATUS.HELD, code, extra);
}

function isValidOutcome(outcome) {
  return Boolean(
    outcome &&
    typeof outcome === 'object' &&
    VALID_OUTCOME_STATUSES.has(outcome.status) &&
    typeof outcome.code === 'string' &&
    outcome.code.length > 0
  );
}

function isNonRetryableCommandError(error) {
  if (!error) return false;
  return (
    error instanceof ValveCommandDisabledError ||
    error instanceof ValveCommandUncertainError ||
    error instanceof PostSendBookkeepingError ||
    error instanceof PreSendValidationError ||
    error.code === OUTCOME_CODES.VALVE_COMMANDS_DISABLED ||
    error.code === OUTCOME_CODES.VALVE_COMMAND_UNCERTAIN ||
    error.code === OUTCOME_CODES.POST_SEND_BOOKKEEPING_FAILED ||
    error.code === OUTCOME_CODES.PRE_SEND_VALIDATION_FAILED ||
    error.retryable === false ||
    error.remoteAttempted === true
  );
}

module.exports = {
  OUTCOME_STATUS,
  OUTCOME_CODES,
  ValveCommandDisabledError,
  ValveCommandUncertainError,
  PostSendBookkeepingError,
  PreSendValidationError,
  processedOutcome,
  ignoredOutcome,
  retryableFailedOutcome,
  heldOutcome,
  isValidOutcome,
  isNonRetryableCommandError
};
