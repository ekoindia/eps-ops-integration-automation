import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Gauge } from "./Gauge";
import type { BarSegment } from "./StackedBar";

const SEGMENTS: BarSegment[] = [
  { key: "answered", family: "good", value: 2, label: "Answered" },
  { key: "asked", family: "info", value: 0, label: "Asked for more" },
  { key: "silent", family: "neutral", value: 58, label: "Not answered" },
];

describe("Gauge", () => {
  it("renders nothing at all when the total is zero", () => {
    const { container } = render(
      <Gauge
        ariaLabel="Threads by what happened to them"
        segments={[{ key: "answered", family: "good", value: 0, label: "Answered" }]}
        centreValue="0%"
      />,
    );
    // Same rule as StackedBar: an empty track reads as a loading skeleton.
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when handed no segments at all", () => {
    const { container } = render(<Gauge ariaLabel="Nothing" segments={[]} centreValue="—" />);
    expect(container).toBeEmptyDOMElement();
  });

  it("drops zero-value segments", () => {
    const { container } = render(
      <Gauge ariaLabel="Threads by what happened" segments={SEGMENTS} centreValue="3%" />,
    );
    // Queried by element rather than with ByTitle: these are SVG <title> children of
    // each arc, which is how SVG spells a tooltip, and ByTitle only matches a title
    // sitting directly under the <svg>.
    const titles = Array.from(container.querySelectorAll("title")).map((n) => n.textContent);
    expect(titles).toEqual(["Answered · 2", "Not answered · 58"]);
  });

  it("carries one summary label, not an enumeration of every count", () => {
    render(<Gauge ariaLabel="Threads by what happened" segments={SEGMENTS} centreValue="3%" />);
    const arc = screen.getByRole("img");
    expect(arc).toHaveAccessibleName("Threads by what happened");
    expect(arc).not.toHaveAccessibleName(/58/);
  });

  it("hides the centre readout from the accessibility tree", () => {
    render(
      <Gauge
        ariaLabel="3% of threads answered"
        segments={SEGMENTS}
        centreValue="3%"
        centreLabel="answered"
      />,
    );
    // It restates the summary label, and the caller's legend below is the real
    // enumeration. Announced, these figures would be read three times over.
    const centre = screen.getByText("3%").parentElement;
    expect(centre).toHaveAttribute("aria-hidden", "true");
  });
});
