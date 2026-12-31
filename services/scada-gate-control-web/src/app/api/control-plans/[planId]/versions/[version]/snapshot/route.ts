import type { NextRequest, NextResponse } from "next/server";
import { proxyControlPlanSnapshot } from "@/lib/control-plans-proxy";

type RouteContext = {
  params: Promise<{ planId: string; version: string }>;
};

export async function GET(
  request: NextRequest,
  context: RouteContext,
): Promise<NextResponse> {
  const { planId, version } = await context.params;
  return proxyControlPlanSnapshot(request, planId, version);
}
