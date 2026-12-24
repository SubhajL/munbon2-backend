import type { NextRequest, NextResponse } from "next/server";
import { proxyScadaSites } from "@/lib/scada-proxy";

export async function GET(request: NextRequest): Promise<NextResponse> {
  return proxyScadaSites(request);
}
