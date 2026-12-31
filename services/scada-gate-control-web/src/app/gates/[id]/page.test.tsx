import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";
import GateDetailPage from "./page";
import type { GateStatus } from "@/lib/api";

const h = vi.hoisted(() => ({
  gateId: "gate-1",
  role: "operator" as "operator" | "viewer" | "admin",
  refresh: vi.fn<() => Promise<string | null>>(),
  fetchMock: vi.fn<typeof fetch>(),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: h.gateId }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => `/gates/${h.gateId}`,
}));

vi.mock("@/components/RequireAuth", () => ({
  RequireAuth: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

vi.mock("@/components/AuthProvider", () => ({
  useAuth: () => ({
    session: { user: { id: "op-1", username: "op", role: h.role } },
    getToken() {
      return "REDACTED";
    },
    refresh: h.refresh,
  }),
}));

function makeStatus(
  id: string,
  name: string,
  opGate: number,
  gateCf: number,
): GateStatus {
  return {
    id,
    name,
    endpoint: { host: "127.0.0.1", port: 502, unitId: 1 },
    registers: { gateLevel: 204, doorSw: 25, horn: 26, opGate, gateCf },
    connection: "ok",
    markerColor: "green",
    lastUpdated: "2024-01-01T00:00:00.000Z",
    lastError: null,
    gateLevel: {
      raw: 2,
      value: {
        level: 2,
        thaiLabel: "เปิดระดับ 1",
        technicalLabel: "Level 2",
        flowRate: 0.5,
      },
      quality: "ok",
      lastUpdated: null,
      lastError: null,
    },
    doorSw: {
      raw: 1,
      value: { closed: true, thaiLabel: "ปิด" },
      quality: "ok",
      lastUpdated: null,
      lastError: null,
    },
    horn: {
      raw: 0,
      value: { on: false, thaiLabel: "ปิด" },
      quality: "ok",
      lastUpdated: null,
      lastError: null,
    },
    gateCf: {
      raw: 0,
      value: { confirmed: false },
      quality: "ok",
      lastUpdated: null,
      lastError: null,
    },
  };
}

function ensureWorkingLocalStorage(): void {
  const candidate = window.localStorage as Partial<Storage> | undefined;
  if (
    candidate &&
    typeof candidate.getItem === "function" &&
    typeof candidate.setItem === "function" &&
    typeof candidate.removeItem === "function" &&
    typeof candidate.clear === "function"
  ) {
    return;
  }
  const store = new Map<string, string>();
  const mockStorage: Storage = {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key) => store.get(key) ?? null,
    key: (index) => Array.from(store.keys())[index] ?? null,
    removeItem: (key) => {
      store.delete(key);
    },
    setItem: (key, value) => {
      store.set(key, String(value));
    },
  };
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: mockStorage,
  });
}

function installMockLocks(): void {
  const held = new Map<string, () => void>();
  const waiters = new Map<string, Array<() => void>>();
  function next(name: string): void {
    const queue = waiters.get(name);
    if (!queue || queue.length === 0) return;
    const fn = queue.shift()!;
    if (queue.length === 0) waiters.delete(name);
    fn();
  }
  const lockManager = {
    request<T>(
      name: string,
      optionsOrCb:
        | { ifAvailable?: boolean }
        | ((lock: { name: string } | null) => Promise<T> | T),
      maybeCb?: (lock: { name: string } | null) => Promise<T> | T,
    ): Promise<T> {
      const options = typeof optionsOrCb === "function" ? {} : optionsOrCb;
      const callback =
        typeof optionsOrCb === "function" ? optionsOrCb : maybeCb!;
      const run = async (): Promise<T> => {
        let released = false;
        const release = () => {
          if (released) return;
          released = true;
          if (held.get(name) === release) {
            held.delete(name);
            next(name);
          }
        };
        held.set(name, release);
        try {
          return await callback({ name });
        } finally {
          release();
        }
      };
      if (!held.has(name)) return run();
      if (options.ifAvailable) return Promise.resolve(callback(null));
      return new Promise<T>((resolve, reject) => {
        const queue = waiters.get(name) ?? [];
        queue.push(() => void run().then(resolve, reject));
        waiters.set(name, queue);
      });
    },
  };
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: lockManager,
  });
}

beforeEach(() => {
  ensureWorkingLocalStorage();
  installMockLocks();
  window.localStorage.clear();
  h.gateId = "gate-1";
  h.role = "operator";
  h.refresh.mockReset().mockResolvedValue(null);
  h.fetchMock.mockReset();
  vi.stubGlobal("fetch", h.fetchMock);
});

describe("GateDetailPage", () => {
  test("displays custom registers in ConfirmCommandModal and surfaces 503 disabled error message", async () => {
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === "/api/scada/gates/gate-1/status") {
        return Response.json(makeStatus("gate-1", "Gate One", 208, 27));
      }
      if (url === "/api/scada/gates/gate-1/command-level") {
        return Response.json(
          { error: "Operator commands are disabled" },
          { status: 503 },
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    const user = userEvent.setup();
    render(<GateDetailPage />);

    await waitFor(() =>
      expect(screen.getByText("Gate One")).toBeInTheDocument(),
    );

    await user.click(screen.getByRole("button", { name: /ระดับ 2|Level 3/i }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("Op_gate Address 208 = 3")).toBeInTheDocument();
    expect(screen.getByText("GateCF Address 27 = 1")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "ยืนยันการสั่งงาน" }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(
        "Operator commands are disabled",
      ),
    );
  });

  test("remounts via key={gateId} clearing open confirmation modal and status message across navigations", async () => {
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === "/api/scada/gates/gate-1/status") {
        return Response.json(makeStatus("gate-1", "Gate One", 208, 27));
      }
      if (url === "/api/scada/gates/gate-2/status") {
        return Response.json(makeStatus("gate-2", "Gate Two", 308, 37));
      }
      if (url === "/api/scada/gates/gate-1/horn") {
        return Response.json(
          { error: "Operator commands are disabled" },
          { status: 503 },
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });

    const user = userEvent.setup();
    const { rerender } = render(<GateDetailPage />);

    await waitFor(() =>
      expect(screen.getByText("Gate One")).toBeInTheDocument(),
    );

    await user.click(screen.getByRole("button", { name: "เปิดไซเรน" }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(
        "Operator commands are disabled",
      ),
    );

    await user.click(screen.getByRole("button", { name: /ระดับ 2|Level 3/i }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    h.gateId = "gate-2";
    rerender(<GateDetailPage />);

    await waitFor(() =>
      expect(screen.getByText("Gate Two")).toBeInTheDocument(),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Operator commands are disabled/),
    ).not.toBeInTheDocument();
  });
});

test("valid encoded Thai route ID is decoded once for status and commands", async () => {
  const gateId = "ประตู-1";
  h.gateId = encodeURIComponent(gateId);
  h.fetchMock.mockImplementation(async (input) => {
    if (
      String(input) === `/api/scada/gates/${encodeURIComponent(gateId)}/status`
    )
      return Response.json(makeStatus(gateId, "Thai Gate", 208, 27));
    if (String(input) === `/api/scada/gates/${encodeURIComponent(gateId)}/horn`)
      return Response.json(
        { error: "Operator commands are disabled" },
        { status: 503 },
      );
    throw new Error(`unexpected request ${input}`);
  });
  render(<GateDetailPage />);
  expect(await screen.findByText("Thai Gate")).toBeInTheDocument();
  expect(h.fetchMock).toHaveBeenCalledWith(
    `/api/scada/gates/${encodeURIComponent(gateId)}/status`,
    expect.anything(),
  );
  await userEvent.click(screen.getByRole("button", { name: "เปิดไซเรน" }));
  expect(
    await screen.findByText(/Operator commands are disabled/),
  ).toBeInTheDocument();
  expect(h.fetchMock).toHaveBeenCalledWith(
    `/api/scada/gates/${encodeURIComponent(gateId)}/horn`,
    expect.objectContaining({ method: "POST" }),
  );
});

test.each(["bad%ZZ", "bad%2Fpath", "%2E%2E"])(
  "invalid route parameter %s never reaches SCADA",
  async (param) => {
    h.gateId = param;
    render(<GateDetailPage />);
    expect(await screen.findByText(/Invalid gate ID/i)).toBeInTheDocument();
    expect(h.fetchMock).not.toHaveBeenCalled();
  },
);

test("does not allow commands before matching status and invalidates confirmation when register evidence changes", async () => {
  vi.useFakeTimers();
  try {
    let resolveStatus!: (value: Response) => void;
    const initial = new Promise<Response>((resolve) => {
      resolveStatus = resolve;
    });
    let response = makeStatus("gate-1", "Gate One", 208, 27);
    h.fetchMock
      .mockImplementationOnce(() => initial)
      .mockImplementation(async () => Response.json(response));
    render(<GateDetailPage />);
    const level = () =>
      screen.getByRole("button", { name: /ระดับ 2|Level 3/i });
    const horn = () => screen.getByRole("button", { name: "เปิดไซเรน" });
    expect(level()).toBeDisabled();
    expect(horn()).toBeDisabled();
    await act(async () => {
      resolveStatus(
        Response.json(makeStatus("wrong-gate", "Wrong Gate", 108, 17)),
      );
      await initial;
    });
    expect(level()).toBeDisabled();
    expect(horn()).toBeDisabled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(level()).toBeEnabled();
    fireEvent.click(level());
    expect(screen.getByText("Op_gate Address 208 = 3")).toBeInTheDocument();
    response = makeStatus("gate-1", "Gate One", 308, 37);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    fireEvent.click(level());
    expect(screen.getByText("Op_gate Address 308 = 3")).toBeInTheDocument();
    expect(
      h.fetchMock.mock.calls.every(([url]) => String(url).endsWith("/status")),
    ).toBe(true);
  } finally {
    vi.useRealTimers();
  }
});

test("ambiguous upstream command failure requires a fresh status check and operator acknowledgement before retry", async () => {
  vi.useFakeTimers();
  try {
    const status = makeStatus("gate-1", "Gate One", 208, 27);
    h.fetchMock.mockImplementation(async (input) => {
      if (String(input).endsWith("/status")) return Response.json(status);
      if (String(input).endsWith("/command-level"))
        return Response.json(
          { error: "SCADA service is unavailable" },
          { status: 503 },
        );
      throw new Error(`unexpected request ${input}`);
    });
    render(<GateDetailPage />);
    await act(async () => {
      await Promise.resolve();
    });
    const level = () =>
      screen.getByRole("button", { name: /ระดับ 2|Level 3/i });
    const horn = () => screen.getByRole("button", { name: "เปิดไซเรน" });
    fireEvent.click(level());
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "ยืนยันการสั่งงาน" }));
    });
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(level()).toBeDisabled();
    expect(horn()).toBeDisabled();
    const acknowledge = () =>
      screen.getByRole("button", { name: /checked gate status/i });
    expect(acknowledge()).toBeDisabled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(acknowledge()).toBeEnabled();
    await act(async () => {
      fireEvent.click(acknowledge());
    });
    expect(level()).toBeEnabled();
    expect(horn()).toBeEnabled();
    expect(
      h.fetchMock.mock.calls.filter(([url]) =>
        String(url).endsWith("/command-level"),
      ),
    ).toHaveLength(1);
  } finally {
    vi.useRealTimers();
  }
});

test("late older poll does not replace newer register evidence or prevent confirmation", async () => {
  vi.useFakeTimers();
  try {
    let resolveOld!: (response: Response) => void;
    const old = new Promise<Response>((resolve) => {
      resolveOld = resolve;
    });
    h.fetchMock
      .mockImplementationOnce(() => old)
      .mockImplementation(async (input) => {
        if (String(input).endsWith("/status"))
          return Response.json(makeStatus("gate-1", "Gate One", 308, 37));
        return Response.json(
          { status: "accepted", pending: false },
          { status: 202 },
        );
      });
    render(<GateDetailPage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    fireEvent.click(screen.getByRole("button", { name: /ระดับ 2|Level 3/i }));
    expect(screen.getByText("Op_gate Address 308 = 3")).toBeInTheDocument();
    await act(async () => {
      resolveOld(Response.json(makeStatus("gate-1", "Gate One", 208, 27)));
      await old;
    });
    expect(screen.getByText("Op_gate Address 308 = 3")).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "ยืนยันการสั่งงาน" }));
    });
    expect(h.fetchMock).toHaveBeenCalledWith(
      "/api/scada/gates/gate-1/command-level",
      expect.objectContaining({ method: "POST" }),
    );
  } finally {
    vi.useRealTimers();
  }
});

function levelButton() {
  return screen.getByRole("button", { name: /ระดับ 2|Level 3/i });
}

function hornButton() {
  return screen.getByRole("button", { name: "เปิดไซเรน" });
}

function acknowledgeButton() {
  return screen.getByRole("button", { name: /checked gate status/i });
}

async function clickAcknowledge() {
  await act(async () => {
    fireEvent.click(acknowledgeButton());
  });
}

async function flushStatus() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
  });
}

async function nextStatusPoll() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3000);
  });
}

async function submitCommand(kind: "level" | "horn") {
  if (kind === "level") {
    fireEvent.click(levelButton());
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "ยืนยันการสั่งงาน" }));
    });
  } else {
    await act(async () => {
      fireEvent.click(hornButton());
    });
  }
}

const typedExecutionFailure = () =>
  Response.json(
    { status: "error", error: "write failed after transmission" },
    { status: 502 },
  );
const ambiguousProxyFailure = () =>
  Response.json({ error: "SCADA service is unavailable" }, { status: 503 });

test.each(["level", "horn"] as const)(
  "structured 502 execution error from %s locks both commands until fresh status and acknowledgement",
  async (kind) => {
    vi.useFakeTimers();
    try {
      const gateId = `partial-write-${kind}`;
      h.gateId = gateId;
      const endpoint = `/api/scada/gates/${gateId}/${kind === "level" ? "command-level" : "horn"}`;
      let connection: GateStatus["connection"] = "ok";
      h.fetchMock.mockImplementation(async (input) => {
        if (String(input) === `/api/scada/gates/${gateId}/status`)
          return Response.json({
            ...makeStatus(gateId, "Partial write gate", 208, 27),
            connection,
          });
        if (String(input) === endpoint) return typedExecutionFailure();
        throw new Error(`unexpected request ${input}`);
      });
      render(<GateDetailPage />);
      await flushStatus();
      await submitCommand(kind);
      expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
      expect(
        screen.getByText(/write failed after transmission/i),
      ).toBeInTheDocument();
      expect(levelButton()).toBeDisabled();
      expect(hornButton()).toBeDisabled();
      expect(acknowledgeButton()).toBeDisabled();
      connection = "offline";
      await nextStatusPoll();
      expect(acknowledgeButton()).toBeDisabled();
      connection = "ok";
      await nextStatusPoll();
      expect(acknowledgeButton()).toBeEnabled();
      await clickAcknowledge();
      expect(levelButton()).toBeEnabled();
      expect(hornButton()).toBeEnabled();
      expect(
        h.fetchMock.mock.calls.filter(([url]) => String(url) === endpoint),
      ).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  },
);

test.each(["before-leaving", "while-away", "after-return"] as const)(
  "gate uncertainty survives full component navigation when command fails %s",
  async (failurePoint) => {
    vi.useFakeTimers();
    try {
      const gateA = `navigation-a-${failurePoint}`;
      const gateB = `navigation-b-${failurePoint}`;
      h.gateId = gateA;
      let resolveCommand!: (response: Response) => void;
      const command = new Promise<Response>((resolve) => {
        resolveCommand = resolve;
      });
      const endpoint = `/api/scada/gates/${gateA}/horn`;
      h.fetchMock.mockImplementation(async (input) => {
        const url = String(input);
        if (url === `/api/scada/gates/${gateA}/status`)
          return Response.json(makeStatus(gateA, "Navigation Gate A", 208, 27));
        if (url === `/api/scada/gates/${gateB}/status`)
          return Response.json(makeStatus(gateB, "Navigation Gate B", 308, 37));
        if (url === endpoint) return command;
        throw new Error(`unexpected request ${url}`);
      });
      async function failCommand() {
        await act(async () => {
          resolveCommand(ambiguousProxyFailure());
          await command;
        });
      }
      const first = render(<GateDetailPage />);
      await flushStatus();
      await submitCommand("horn");
      expect(levelButton()).toBeDisabled();
      expect(hornButton()).toBeDisabled();
      if (failurePoint === "before-leaving") {
        await failCommand();
        expect(acknowledgeButton()).toBeDisabled();
      }
      first.unmount();
      h.gateId = gateB;
      const second = render(<GateDetailPage />);
      await flushStatus();
      expect(levelButton()).toBeEnabled();
      expect(hornButton()).toBeEnabled();
      expect(
        screen.queryByText(/command outcome unknown/i),
      ).not.toBeInTheDocument();
      if (failurePoint === "while-away") await failCommand();
      expect(levelButton()).toBeEnabled();
      expect(hornButton()).toBeEnabled();
      second.unmount();
      h.gateId = gateA;
      render(<GateDetailPage />);
      await flushStatus();
      expect(levelButton()).toBeDisabled();
      expect(hornButton()).toBeDisabled();
      if (failurePoint === "after-return") {
        expect(
          screen.queryByRole("button", { name: /checked gate status/i }),
        ).not.toBeInTheDocument();
        await failCommand();
        expect(acknowledgeButton()).toBeDisabled();
        await nextStatusPoll();
      }
      expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
      expect(acknowledgeButton()).toBeEnabled();
      expect(levelButton()).toBeDisabled();
      expect(hornButton()).toBeDisabled();
      await clickAcknowledge();
      expect(levelButton()).toBeEnabled();
      expect(hornButton()).toBeEnabled();
      expect(
        h.fetchMock.mock.calls.filter(([url]) => String(url) === endpoint),
      ).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  },
);

test("known accepted command completing while away releases only its gate without recreating a prior toast", async () => {
  vi.useFakeTimers();
  try {
    const gateA = "known-outcome-a";
    const gateB = "known-outcome-b";
    h.gateId = gateA;
    let resolveCommand!: (response: Response) => void;
    const command = new Promise<Response>((resolve) => {
      resolveCommand = resolve;
    });
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === `/api/scada/gates/${gateA}/status`)
        return Response.json(makeStatus(gateA, "Accepted Gate A", 208, 27));
      if (url === `/api/scada/gates/${gateB}/status`)
        return Response.json(makeStatus(gateB, "Accepted Gate B", 308, 37));
      if (url === `/api/scada/gates/${gateA}/horn`) return command;
      throw new Error(`unexpected request ${url}`);
    });
    const first = render(<GateDetailPage />);
    await flushStatus();
    await submitCommand("horn");
    expect(hornButton()).toBeDisabled();
    first.unmount();
    h.gateId = gateB;
    const second = render(<GateDetailPage />);
    await flushStatus();
    expect(hornButton()).toBeEnabled();
    await act(async () => {
      resolveCommand(
        Response.json({ status: "accepted", pending: false }, { status: 202 }),
      );
      await command;
    });
    second.unmount();
    h.gateId = gateA;
    render(<GateDetailPage />);
    await flushStatus();
    expect(hornButton()).toBeEnabled();
    expect(levelButton()).toBeEnabled();
    expect(
      screen.queryByText(/command outcome unknown|สั่งงานสำเร็จ/),
    ).not.toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

test("a gate read started before off-screen failure cannot acknowledge the uncertain command", async () => {
  vi.useFakeTimers();
  try {
    const gateA = "watermark-a";
    const gateB = "watermark-b";
    h.gateId = gateA;
    let resolveCommand!: (response: Response) => void;
    let resolveOldRead!: (response: Response) => void;
    const command = new Promise<Response>((resolve) => {
      resolveCommand = resolve;
    });
    const oldRead = new Promise<Response>((resolve) => {
      resolveOldRead = resolve;
    });
    let readsA = 0;
    const statusA = makeStatus(gateA, "Watermark A", 208, 27);
    h.fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url === `/api/scada/gates/${gateA}/status`)
        return ++readsA === 2 ? oldRead : Response.json(statusA);
      if (url === `/api/scada/gates/${gateB}/status`)
        return Response.json(makeStatus(gateB, "Watermark B", 308, 37));
      if (url === `/api/scada/gates/${gateA}/horn`) return command;
      throw new Error(`unexpected request ${url}`);
    });
    const first = render(<GateDetailPage />);
    await flushStatus();
    await submitCommand("horn");
    first.unmount();
    h.gateId = gateB;
    const second = render(<GateDetailPage />);
    await flushStatus();
    second.unmount();
    h.gateId = gateA;
    render(<GateDetailPage />);
    await flushStatus();
    expect(readsA).toBe(2);
    expect(hornButton()).toBeDisabled();
    await act(async () => {
      resolveCommand(ambiguousProxyFailure());
      await command;
    });
    await act(async () => {
      resolveOldRead(Response.json(statusA));
      await oldRead;
    });
    expect(acknowledgeButton()).toBeDisabled();
    await nextStatusPoll();
    expect(acknowledgeButton()).toBeEnabled();
    await clickAcknowledge();
    expect(hornButton()).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

test("viewer cannot clear gate uncertainty after same-tab session change; operator must acknowledge", async () => {
  vi.useFakeTimers();
  try {
    const gateId = "role-ack-gate";
    h.gateId = gateId;
    h.fetchMock.mockImplementation(async (input) => {
      if (String(input) === `/api/scada/gates/${gateId}/status`)
        return Response.json(makeStatus(gateId, "Role gate", 208, 27));
      if (String(input) === `/api/scada/gates/${gateId}/horn`)
        return ambiguousProxyFailure();
      throw new Error(`unexpected request ${input}`);
    });
    const first = render(<GateDetailPage />);
    await flushStatus();
    await submitCommand("horn");
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    first.unmount();
    h.role = "viewer";
    const viewer = render(<GateDetailPage />);
    await flushStatus();
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(acknowledgeButton()).toBeDisabled();
    fireEvent.click(acknowledgeButton());
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(hornButton()).toBeDisabled();
    viewer.unmount();
    h.role = "admin";
    render(<GateDetailPage />);
    await flushStatus();
    expect(acknowledgeButton()).toBeEnabled();
    expect(hornButton()).toBeDisabled();
    expect(levelButton()).toBeDisabled();
    await clickAcknowledge();
    expect(hornButton()).toBeEnabled();
    expect(levelButton()).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

test("contradictory 409 execution-error body stays uncertain and typed 409 rejection releases pending", async () => {
  vi.useFakeTimers();
  try {
    const gateId = "contradictory-outcome-gate";
    h.gateId = gateId;
    let posts = 0;
    h.fetchMock.mockImplementation(async (input) => {
      if (String(input) === `/api/scada/gates/${gateId}/status`)
        return Response.json(makeStatus(gateId, "Conflict gate", 208, 27));
      if (String(input) === `/api/scada/gates/${gateId}/horn`) {
        return ++posts === 1
          ? Response.json(
              { status: "error", error: "execution failed" },
              { status: 409 },
            )
          : Response.json(
              { status: "rejected", reason: "data_offline" },
              { status: 409 },
            );
      }
      throw new Error(`unexpected request ${input}`);
    });
    render(<GateDetailPage />);
    await flushStatus();
    await submitCommand("horn");
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(hornButton()).toBeDisabled();
    expect(levelButton()).toBeDisabled();
    await nextStatusPoll();
    await clickAcknowledge();
    expect(hornButton()).toBeEnabled();
    await submitCommand("horn");
    expect(screen.getByText(/rejected.*data_offline/i)).toBeInTheDocument();
    expect(hornButton()).toBeEnabled();
    expect(levelButton()).toBeEnabled();
    expect(
      screen.queryByText(/command outcome unknown/i),
    ).not.toBeInTheDocument();
    expect(posts).toBe(2);
  } finally {
    vi.useRealTimers();
  }
});

test.each(["level", "horn"] as const)(
  "known revocation-store guard denial on %s releases pending with diagnostic",
  async (kind) => {
    vi.useFakeTimers();
    try {
      const gateId = `revocation-denial-${kind}`;
      h.gateId = gateId;
      const endpoint = `/api/scada/gates/${gateId}/${kind === "level" ? "command-level" : "horn"}`;
      h.fetchMock.mockImplementation(async (input) => {
        if (String(input) === `/api/scada/gates/${gateId}/status`)
          return Response.json(makeStatus(gateId, "Guard gate", 208, 27));
        if (String(input) === endpoint)
          return Response.json(
            { error: "token revocation store is unavailable" },
            { status: 503 },
          );
        throw new Error(`unexpected request ${input}`);
      });
      render(<GateDetailPage />);
      await flushStatus();
      await submitCommand(kind);
      expect(
        screen.getByText(/token revocation store is unavailable/i),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(/command outcome unknown/i),
      ).not.toBeInTheDocument();
      expect(levelButton()).toBeEnabled();
      expect(hornButton()).toBeEnabled();
      expect(
        h.fetchMock.mock.calls.filter(([url]) => String(url) === endpoint),
      ).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  },
);

test.each(["level", "horn"] as const)(
  "ambiguous first 401 from %s is not replayed and keeps both controls locked",
  async (kind) => {
    vi.useFakeTimers();
    try {
      const gateId = `ambiguous-401-${kind}`;
      h.gateId = gateId;
      h.refresh.mockResolvedValue("renewed");
      const endpoint = `/api/scada/gates/${gateId}/${kind === "level" ? "command-level" : "horn"}`;
      let posts = 0;
      h.fetchMock.mockImplementation(async (input) => {
        if (String(input) === `/api/scada/gates/${gateId}/status`)
          return Response.json(
            makeStatus(gateId, "Ambiguous auth gate", 208, 27),
          );
        if (String(input) === endpoint)
          return ++posts === 1
            ? Response.json(
                { status: "error", error: "execution failed" },
                { status: 401 },
              )
            : Response.json(
                { status: "accepted", pending: false },
                { status: 202 },
              );
        throw new Error(`unexpected request ${input}`);
      });
      render(<GateDetailPage />);
      await flushStatus();
      await submitCommand(kind);
      expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
      expect(levelButton()).toBeDisabled();
      expect(hornButton()).toBeDisabled();
      expect(h.refresh).not.toHaveBeenCalled();
      expect(posts).toBe(1);
      expect(acknowledgeButton()).toBeDisabled();
      await nextStatusPoll();
      expect(acknowledgeButton()).toBeEnabled();
      await clickAcknowledge();
      expect(levelButton()).toBeEnabled();
      expect(hornButton()).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  },
);

test("contradictory 401 with pending:true does not replay and locks both controls", async () => {
  vi.useFakeTimers();
  try {
    const gateId = "contradictory-pending-401";
    h.gateId = gateId;
    h.refresh.mockResolvedValue("renewed");
    let posts = 0;
    h.fetchMock.mockImplementation(async (input) => {
      if (String(input) === `/api/scada/gates/${gateId}/status`)
        return Response.json(makeStatus(gateId, "Pending 401 Gate", 208, 27));
      if (String(input) === `/api/scada/gates/${gateId}/horn`) {
        posts += 1;
        return Response.json(
          { error: "denied", pending: true },
          { status: 401 },
        );
      }
      throw new Error(`unexpected request ${input}`);
    });
    render(<GateDetailPage />);
    await flushStatus();
    await submitCommand("horn");
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(levelButton()).toBeDisabled();
    expect(hornButton()).toBeDisabled();
    expect(h.refresh).not.toHaveBeenCalled();
    expect(posts).toBe(1);
    await nextStatusPoll();
    await clickAcknowledge();
    expect(levelButton()).toBeEnabled();
    expect(hornButton()).toBeEnabled();
  } finally {
    vi.useRealTimers();
  }
});

test("persisted uncertainty lock in localStorage survives reload and enforces command-capable role acknowledgement", async () => {
  vi.useFakeTimers();
  try {
    const gateId = "reload-persisted-gate";
    h.gateId = gateId;
    window.localStorage.setItem(
      `sgc:gate-command-interlock:v1:${encodeURIComponent(gateId)}`,
      JSON.stringify({
        v: 1,
        status: "uncertain",
        kind: "level",
        attemptId: "prior-attempt-1",
        originTabId: "prior-tab",
        revision: 2,
      }),
    );
    h.fetchMock.mockImplementation(async (input) => {
      if (String(input) === `/api/scada/gates/${gateId}/status`)
        return Response.json(makeStatus(gateId, "Reload Gate", 208, 27));
      throw new Error(`unexpected request ${input}`);
    });

    // Viewer sees the persisted alert after reload but cannot acknowledge.
    h.role = "viewer";
    const viewerView = render(<GateDetailPage />);
    await flushStatus();
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(acknowledgeButton()).toBeDisabled();
    viewerView.unmount();

    // Operator sees the persisted alert, gets a fresh connected status read, and acknowledges.
    h.role = "operator";
    render(<GateDetailPage />);
    await flushStatus();
    expect(screen.getByText(/command outcome unknown/i)).toBeInTheDocument();
    expect(acknowledgeButton()).toBeEnabled();
    await clickAcknowledge();
    expect(levelButton()).toBeEnabled();
    expect(hornButton()).toBeEnabled();
    expect(
      window.localStorage.getItem(
        `sgc:gate-command-interlock:v1:${encodeURIComponent(gateId)}`,
      ),
    ).toBeNull();
  } finally {
    window.localStorage.removeItem(
      `sgc:gate-command-interlock:v1:${encodeURIComponent("reload-persisted-gate")}`,
    );
    vi.useRealTimers();
  }
});
