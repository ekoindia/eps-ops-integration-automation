import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StackedBar, type BarSegment } from "./StackedBar";

/**
 * The first component test in this repo, and it exists because both hand-rolled
 * copies this primitive replaced got one of these two cases wrong.
 */

const SEGMENTS: BarSegment[] = [
  { key: "refused", family: "warn", value: 30, label: "Refused" },
  { key: "sent", family: "good", value: 10, label: "Answered" },
];

function widths(): string[] {
  const track = screen.getByRole("img");
  return Array.from(track.children).map((node) => (node as HTMLElement).style.width);
}

describe("StackedBar", () => {
  it("renders nothing at all when the total is zero", () => {
    const { container } = render(
      <StackedBar
        ariaLabel="Threads by what happened to them"
        segments={[{ key: "sent", family: "good", value: 0, label: "Answered" }]}
      />,
    );
    // Not an empty track: a bar of no segments reads as a loading skeleton.
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when handed no segments at all", () => {
    const { container } = render(<StackedBar ariaLabel="Nothing" segments={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("drops zero-value segments rather than rendering them invisibly", () => {
    render(
      <StackedBar
        ariaLabel="Requests by stage"
        segments={[
          ...SEGMENTS,
          { key: "failed", family: "bad", value: 0, label: "Could not finish" },
        ]}
      />,
    );
    // A zero-width span is invisible on screen and still in the a11y tree, which is
    // how a screen reader walked fifteen stages to describe two.
    expect(widths()).toHaveLength(2);
  });

  it("gives each segment its share of the whole", () => {
    render(<StackedBar ariaLabel="Requests by stage" segments={SEGMENTS} />);
    expect(widths()).toEqual(["75%", "25%"]);
  });

  it("carries one summary label, not an enumeration of every count", () => {
    render(<StackedBar ariaLabel="Decisions by outcome group" segments={SEGMENTS} />);
    const track = screen.getByRole("img");
    expect(track).toHaveAccessibleName("Decisions by outcome group");
    // The list beneath a bar is the accessible enumeration; repeating it here makes
    // a screen reader read every count twice.
    expect(track).not.toHaveAccessibleName(/30/);
  });

  it("names each segment and its count in the tooltip", () => {
    render(<StackedBar ariaLabel="Requests by stage" segments={SEGMENTS} />);
    expect(screen.getByTitle("Refused · 30")).toBeInTheDocument();
    expect(screen.getByTitle("Answered · 10")).toBeInTheDocument();
  });
});
