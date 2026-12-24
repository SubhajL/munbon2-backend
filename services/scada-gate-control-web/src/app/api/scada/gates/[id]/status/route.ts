import type { NextRequest, NextResponse } from "next/server";
import { proxyScadaGateStatus } from "@/lib/scada-proxy";

type RouteContext = {
  params: Promise<{ id: string }>;
};

export async function GET(
  request: NextRequest,
  context: RouteContext,
): Promise<NextResponse> {
  const { id } = await context.params;
  return proxyScadaGateStatus(request, id);
}
