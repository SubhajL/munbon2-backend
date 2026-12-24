import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { test, expect, vi } from "vitest";
import { MapView } from "./MapView";
import type { SiteSummary } from "@/lib/api";

vi.mock("react-map-gl/maplibre", () => ({
  default: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  Marker: ({
    longitude,
    latitude,
    children,
  }: {
    longitude: number;
    latitude: number;
    children: ReactNode;
  }) => {
    if (!Number.isFinite(longitude) || !Number.isFinite(latitude))
      throw new Error("invalid marker coordinates");
    return (
      <div data-testid="marker" data-coords={`${longitude},${latitude}`}>
        {children}
      </div>
    );
  },
  Popup: ({ children }: { children: ReactNode }) => (
    <div data-testid="popup">{children}</div>
  ),
}));

const site = (id: string, coords?: SiteSummary["coords"]): SiteSummary => ({
  id,
  name: id,
  connection: "ok",
  markerColor: "green",
  lastUpdated: null,
  coords,
});

test("valid prototype-named unmapped gate produces no marker or map popup and backend coordinates win", () => {
  render(
    <MapView
      sites={[site("waste-way", { lng: 102, lat: 15 }), site("toString")]}
      selectedId="toString"
      onSelect={vi.fn()}
      renderPopup={() => "gate popup"}
    />,
  );
  const markers = screen.getAllByTestId("marker");
  expect(markers).toHaveLength(1);
  expect(markers[0]).toHaveAttribute("data-coords", "102,15");
  expect(screen.queryByTestId("popup")).not.toBeInTheDocument();
});
