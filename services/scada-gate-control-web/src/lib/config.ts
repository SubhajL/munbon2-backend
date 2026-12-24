/**
 * Public (browser-visible) client config. Server-only upstream origins and the
 * operator-command kill switch live exclusively in `*-proxy.ts` modules and
 * App Router handlers so they are never bundled into client code.
 */

/**
 * Dev-only escape hatch: when set outside production, the app skips the login
 * flow and uses this token as the Bearer for SCADA calls. Disabled in production.
 */
export const DEV_TOKEN =
  process.env.NODE_ENV === "production"
    ? undefined
    : process.env.NEXT_PUBLIC_DEV_TOKEN || undefined;
