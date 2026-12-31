import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "jest-axe";
import { describe, expect, test, vi } from "vitest";
import { SystemPanel } from "./SystemPanel";

describe("SystemPanel", () => {
  test("renders the system title and per-status connection counts", () => {
    render(<SystemPanel summary={{ online: 2, stale: 1, offline: 0 }} />);
    expect(
      screen.getByRole("heading", { name: /มูลบน เฟส 2/ }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("status-pill-online")).toHaveTextContent("2");
    expect(screen.getByTestId("status-pill-stale")).toHaveTextContent("1");
    expect(screen.getByTestId("status-pill-offline")).toHaveTextContent("0");
  });

  test("shows an error alert (not counts) when the API is unreachable", () => {
    render(
      <SystemPanel
        summary={{ online: 0, stale: 0, offline: 0 }}
        error="HTTP 500"
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Cannot reach the gate API",
    );
    expect(screen.queryByTestId("status-pill-online")).not.toBeInTheDocument();
  });

  test("renders clickable multi-gate list with encoded direct control links and stays axe-clean", async () => {
    const onSelectSite = vi.fn();
    const { container } = render(
      <SystemPanel
        summary={{ online: 2, stale: 0, offline: 0 }}
        sites={[
          {
            id: "waste-way",
            name: "Waste Way",
            connection: "ok",
            markerColor: "green",
            lastUpdated: null,
          },
          {
            id: "gate 2",
            name: "Gate Two",
            connection: "stale",
            markerColor: "yellow",
            lastUpdated: null,
          },
        ]}
        selectedId="waste-way"
        onSelectSite={onSelectSite}
      />,
    );

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Gate Two/i }));
    expect(onSelectSite).toHaveBeenCalledWith("gate 2");

    const links = screen.getAllByRole("link", { name: /ควบคุม|Control/i });
    expect(links.map((el) => el.getAttribute("href"))).toEqual([
      "/gates/waste-way",
      "/gates/gate%202",
    ]);
    expect(await axe(container)).toHaveNoViolations();
  });

  test("has no accessibility violations", async () => {
    const { container } = render(
      <SystemPanel summary={{ online: 1, stale: 0, offline: 0 }} />,
    );
    expect(await axe(container)).toHaveNoViolations();
  });
});

test("retained unmapped sites remain selectable during a poll error", async () => {
  const select = vi.fn();
  render(
    <SystemPanel
      summary={{ online: 1, stale: 0, offline: 0 }}
      error="HTTP 503"
      sites={[
        {
          id: "gate-2",
          name: "Gate Two",
          connection: "ok",
          markerColor: "green",
          lastUpdated: null,
        },
      ]}
      onSelectSite={select}
    />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("HTTP 503");
  await userEvent.click(screen.getByRole("button", { name: "Gate Two" }));
  expect(select).toHaveBeenCalledWith("gate-2");
  expect(
    screen.getByRole("link", { name: /Control Gate Two/ }),
  ).toHaveAttribute("href", "/gates/gate-2");
});

test("omits control link without throwing URIError when a site ID contains an unpaired surrogate", () => {
  render(
    <SystemPanel
      summary={{ online: 1, stale: 0, offline: 0 }}
      sites={[
        {
          id: "bad-\uD800",
          name: "Broken Gate",
          connection: "ok",
          markerColor: "green",
          lastUpdated: null,
        },
      ]}
    />,
  );
  expect(screen.getByText("Broken Gate")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Control Broken Gate/ })).not.toBeInTheDocument();
});
