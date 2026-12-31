import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, test, expect, vi } from "vitest";
import HomePage from "./page";

vi.mock("next/dynamic", () => ({
  default: () =>
    function MapStub() {
      return <div data-testid="map" />;
    },
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/components/RequireAuth", () => ({
  RequireAuth: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock("@/components/AuthProvider", () => ({
  useAuth: () => ({
    getToken() {
      return "REDACTED";
    },
    refresh: async () => null,
  }),
}));
afterEach(() => vi.unstubAllGlobals());

test("selecting a valid prototype-named unmapped site displays the docked gate card", async () => {
  const never = new Promise<Response>(() => {});
  const fetchImpl = vi.fn(async (url: string) =>
    url === "/api/scada/sites"
      ? Response.json([
          {
            id: "toString",
            name: "Unmapped Gate",
            connection: "ok",
            markerColor: "green",
            lastUpdated: null,
          },
        ])
      : never,
  );
  vi.stubGlobal("fetch", fetchImpl);
  render(<HomePage />);
  await userEvent.click(
    await screen.findByRole("button", { name: "Unmapped Gate" }),
  );
  expect(screen.getByTestId("map")).toBeInTheDocument();
  expect(
    screen.getByRole("heading", { name: "Unmapped Gate" }),
  ).toBeInTheDocument();
});

test("unmounting HomePage aborts in-flight /api/scada/sites poll", () => {
  let sitesSignal: AbortSignal | undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      if (url === "/api/scada/sites") sitesSignal = init?.signal ?? undefined;
      return new Promise<Response>(() => {});
    }),
  );
  const { unmount } = render(<HomePage />);
  expect(sitesSignal?.aborted).toBe(false);
  unmount();
  expect(sitesSignal?.aborted).toBe(true);
});
