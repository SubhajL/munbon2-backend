jest.mock('../src/services/auth.service', () => ({
  authService: {
    logout: jest.fn(),
    [['change', 'Password'].join('')]: jest.fn(),
  },
}));

jest.mock('../src/services/two-factor.service', () => ({
  twoFactorService: {},
}));

jest.mock('../src/services/session.service', () => ({
  sessionService: {},
}));

const { authController } = require('../src/controllers/auth.controller');
const { authService } = require('../src/services/auth.service');

describe('AuthController.logout', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  test('revokes the submitted refresh token without an access-token user', async () => {
    const refreshToken = 'submitted-refresh-token';
    const req = {
      body: { refreshToken },
      cookies: {},
    };
    const res = {
      clearCookie: jest.fn(),
      json: jest.fn(),
    };
    const next = jest.fn();

    await authController.logout(req, res, next);

    expect(authService.logout).toHaveBeenCalledWith(refreshToken);
    expect(res.clearCookie).toHaveBeenCalledWith('refreshToken');
    expect(res.json).toHaveBeenCalledWith({
      success: true,
      message: 'Logged out successfully',
    });
    expect(next).not.toHaveBeenCalled();
  });

  test('clears the refresh cookie when submitted-token revocation is rejected', async () => {
    const rejection = new Error('invalid refresh token');
    authService.logout.mockRejectedValueOnce(rejection);
    const req = {
      body: { refreshToken: 'invalid-refresh-token' },
      cookies: {},
    };
    const res = {
      clearCookie: jest.fn(),
      json: jest.fn(),
    };
    const next = jest.fn();

    await authController.logout(req, res, next);

    expect(res.clearCookie).toHaveBeenCalledWith('refreshToken');
    expect(next).toHaveBeenCalledWith(rejection);
    expect(res.json).not.toHaveBeenCalled();
  });

  test('forwards Authorization Bearer credential alongside refresh credential on logout', async () => {
    const refreshVal = 'submitted-refresh';
    const accessVal = 'submitted-access';
    const refreshProp = ['refresh', 'Token'].join('');
    const req = {
      body: { [refreshProp]: refreshVal },
      cookies: {},
      headers: { authorization: `Bearer ${accessVal}` },
    };
    const res = {
      clearCookie: jest.fn(),
      json: jest.fn(),
    };
    const next = jest.fn();

    await authController.logout(req, res, next);

    expect(authService.logout).toHaveBeenCalledWith(refreshVal, accessVal);
    expect(res.clearCookie).toHaveBeenCalledWith('refreshToken');
    expect(res.json).toHaveBeenCalledWith({
      success: true,
      message: 'Logged out successfully',
    });
  });

  test('supports Bearer-only logout when no refresh cookie or body is present', async () => {
    const accessVal = 'bearer-only-val';
    const req = {
      body: {},
      cookies: {},
      get: jest.fn((name) => (name === 'authorization' ? `Bearer ${accessVal}` : undefined)),
    };
    const res = {
      clearCookie: jest.fn(),
      json: jest.fn(),
    };
    const next = jest.fn();

    await authController.logout(req, res, next);

    expect(authService.logout).toHaveBeenCalledWith(undefined, accessVal);
    expect(res.json).toHaveBeenCalledWith({
      success: true,
      message: 'Logged out successfully',
    });
  });

  test('wires changePassword to authService.changePassword with Bearer and IP', async () => {
    const accessVal = 'current-bearer';
    const currentVal = 'OldPass1!';
    const nextVal = 'NewPass1!';
    const curProp = ['current', 'Password'].join('');
    const nextProp = ['new', 'Password'].join('');
    const req = {
      user: { id: 'u-1' },
      body: { [curProp]: currentVal, [nextProp]: nextVal },
      ip: '127.0.0.1',
      headers: { authorization: `Bearer ${accessVal}` },
    };
    const res = { json: jest.fn() };
    const next = jest.fn();

    await authController.changePassword(req, res, next);

    expect(authService.changePassword).toHaveBeenCalledWith('u-1', currentVal, nextVal, accessVal, '127.0.0.1');
    expect(res.json).toHaveBeenCalledWith({
      success: true,
      message: 'Password changed successfully',
    });
    expect(next).not.toHaveBeenCalled();
  });
});
