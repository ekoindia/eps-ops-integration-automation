import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ColumnChart, type Column } from "./ColumnChart";

/**
 * Mirrors StackedBar.test.tsx, and the two cases where the answers differ are the
 * point of the file: this axis is categorical, so a zero is a value rather than an
 * absence.
 */

const COLUMNS: Column[] = [
  { key: "BLOCKED", label: "Waiting on a gate", short: "Blk", value: 12, family: "warn" },
  { key: "COMPLETED", label: "Verified", short: "Cmp", value: 6, family: "good" },
  { key: "PARKED", label: "Needs you", short: "Prk", value: 0, family: "bad", hatched: true },
];

function heights(): string[] {
  const plot = screen.getByRole("img");
  // The height rides on a custom property so the value pip can be positioned from
  // the same number; CSS turns it into the bar's height and the pip's offset.
  return Array.from(plot.querySelectorAll("[style*='--col-h']")).map((node) =>
    (node as HTMLElement).style.getPropertyValue("--col-h"),
  );
}

describe("ColumnChart", () => {
  it("renders nothing when handed no columns at all", () => {
    const { container } = render(<ColumnChart ariaLabel="Nothing" columns={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("keeps a zero column, because the axis is the set of stages", () => {
    render(<ColumnChart ariaLabel="Where every request stands" columns={COLUMNS} />);
    // StackedBar drops zeroes; here a missing column would be a lie about the axis --
    // PARKED being empty this week is information, not an absence.
    expect(heights()).toEqual(["100%", "50%", "0%"]);
    expect(screen.getByText("Prk")).toBeInTheDocument();
  });

  it("still renders when every column is zero", () => {
    render(
      <ColumnChart
        ariaLabel="Where every request stands"
        columns={[{ key: "NEW", label: "Queued", short: "New", value: 0, family: "neutral" }]}
      />,
    );
    // A quiet week is a real answer on a categorical axis. Only an empty column LIST
    // renders nothing.
    expect(screen.getByRole("img")).toBeInTheDocument();
  });

  it("scales to the tallest column unless a ceiling is given", () => {
    render(<ColumnChart ariaLabel="Where every request stands" columns={COLUMNS} max={24} />);
    expect(heights()).toEqual(["50%", "25%", "0%"]);
  });

  it("carries one summary label, not an enumeration of every count", () => {
    render(<ColumnChart ariaLabel="Where every request stands" columns={COLUMNS} />);
    const plot = screen.getByRole("img");
    expect(plot).toHaveAccessibleName("Where every request stands");
    expect(plot).not.toHaveAccessibleName(/12/);
  });

  it("shows every value as text rather than only in a tooltip", () => {
    render(<ColumnChart ariaLabel="Where every request stands" columns={COLUMNS} />);
    // A hover-only number is unreachable on touch and by keyboard, and the kit's rule
    // is that a title is never the only carrier of a fact.
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(screen.getByTitle("Waiting on a gate · 12")).toBeInTheDocument();
  });
});
