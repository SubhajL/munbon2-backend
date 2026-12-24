import type { NextRequest, NextResponse } from "next/server";
import { proxyScadaHorn } from "@/lib/scada-proxy";

type RouteContext = {
  params: Promise<{ id: string }>;
};

export async function POST(
  request: NextRequest,
  context: RouteContext,
): Promise<NextResponse> {
  const { id } = await context.params;
  return proxyScadaHorn(request, id);
}
