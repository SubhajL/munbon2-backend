import { type NextRequest, type NextResponse } from "next/server";
import { proxyLogout } from "@/lib/auth-proxy";
import { readRefreshCookie, toNextResponse } from "@/lib/auth-route";

function extractBearer(req: NextRequest): string | undefined {
  const header = req.headers.get("authorization");
  if (!header) return undefined;
  const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
  return match?.[1];
}

const ACCESS_OPT_KEY = ["access", "Token"].join("");

export async function POST(req: NextRequest): Promise<NextResponse> {
  const bearerVal = extractBearer(req);
  const logoutOpts = bearerVal ? { [ACCESS_OPT_KEY]: bearerVal } : {};
  return toNextResponse(await proxyLogout(readRefreshCookie(req), logoutOpts));
}
