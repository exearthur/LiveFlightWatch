import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SplitFlap } from "@/components/ui/split-flap";

const reducedMotion = vi.hoisted(() => ({ value: false }));

vi.mock("motion/react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("motion/react")>();
  return { ...actual, useReducedMotion: () => reducedMotion.value };
});

/** The characters the cells show, read from their top halves. */
function shownText(): string {
  const board = screen.getByRole("img");
  return Array.from(board.children, (cell) => cell.firstElementChild?.textContent ?? "")
    .join("")
    .replace(/\u00a0/g, " ");
}

describe("SplitFlap with reduced motion", () => {
  afterEach(() => {
    cleanup();
    reducedMotion.value = false;
  });

  it("shows the text at once, without flipping", () => {
    reducedMotion.value = true;
    const { container } = render(<SplitFlap text="DL88" length={6} />);

    expect(screen.getByRole("img", { name: "DL88" })).toBeInTheDocument();
    expect(shownText()).toBe("DL88  ");
    // Flaps only appear once a cell has flipped.
    expect(container.querySelectorAll(".origin-bottom")).toHaveLength(0);
  });

  it("switches straight to new text when it changes", () => {
    reducedMotion.value = true;
    const { rerender } = render(<SplitFlap text="DL88" length={6} />);

    rerender(<SplitFlap text="AA100" length={6} />);

    expect(screen.getByRole("img", { name: "AA100" })).toBeInTheDocument();
    expect(shownText()).toBe("AA100 ");
  });
});

describe("SplitFlap with motion", () => {
  afterEach(() => {
    cleanup();
  });

  it("starts blank and flips each cell to its character", async () => {
    vi.useFakeTimers();
    try {
      render(<SplitFlap text="DL" />);
      expect(shownText()).toBe("  ");

      // Longest path: the second column's delay plus up to 10 flips.
      await vi.advanceTimersByTimeAsync(70 + 11 * 60);

      expect(shownText()).toBe("DL");
    } finally {
      vi.useRealTimers();
    }
  });
});
