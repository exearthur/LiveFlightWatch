import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Favorite } from "@/hooks/useFavorites";
import type { SavedFlight } from "@/hooks/useSavedFlights";
import { ALL_STATUSES } from "@/lib/flightFilters";
import Favorites from "@/pages/Favorites";

const jfkDelta: Favorite = {
  airport: "JFK",
  direction: "departures",
  airline: "Delta Air Lines",
  status: ALL_STATUSES,
};

const aa100: SavedFlight = {
  flightNumber: "AA100",
  airline: "American Airlines",
  origin: "JFK",
  destination: "LAX",
};

/** Shows where a row's link went, in place of the real board. */
function Destination() {
  const location = useLocation();
  return <p data-testid="location">{`${location.pathname}${location.search}`}</p>;
}

function renderFavorites() {
  return render(
    <MemoryRouter initialEntries={["/favorites"]}>
      <Routes>
        <Route path="/favorites" element={<Favorites />} />
        <Route path="/flights" element={<Destination />} />
        <Route path="/" element={<Destination />} />
      </Routes>
    </MemoryRouter>,
  );
}

function rows() {
  return screen.getAllByRole("listitem");
}

describe("Favorites page", () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem("lfw:favorites", JSON.stringify([jfkDelta]));
    localStorage.setItem("lfw:saved-flights", JSON.stringify([aa100]));
  });

  afterEach(() => {
    cleanup();
  });

  it("keeps each row's remove button outside its link", () => {
    const { container } = renderFavorites();

    expect(rows()).toHaveLength(2);
    expect(container.querySelector("a button")).toBeNull();
    for (const row of rows()) {
      expect(within(row).getAllByRole("link")).toHaveLength(1);
      expect(within(row).getAllByRole("button")).toHaveLength(1);
    }
  });

  it("opens a saved board from its row link", async () => {
    renderFavorites();

    await userEvent.click(within(rows()[0]).getByRole("link"));

    expect(screen.getByTestId("location")).toHaveTextContent(
      "/flights?airport=JFK&airline=Delta+Air+Lines",
    );
  });

  it("opens a saved flight from its row link", async () => {
    renderFavorites();

    await userEvent.click(within(rows()[1]).getByRole("link"));

    expect(screen.getByTestId("location")).toHaveTextContent("/?mode=flight&flight=AA100");
  });

  it("removes a board with its button without opening it", async () => {
    renderFavorites();

    await userEvent.click(
      screen.getByRole("button", { name: "Remove JFK · Departures · Delta Air Lines from favorites" }),
    );

    expect(screen.getByRole("heading", { name: "Favorites" })).toBeInTheDocument();
    expect(screen.queryByTestId("location")).not.toBeInTheDocument();
    expect(rows()).toHaveLength(1);
    expect(JSON.parse(localStorage.getItem("lfw:favorites") ?? "null")).toEqual([]);
  });

  it("removes a saved flight with its button without opening it", async () => {
    renderFavorites();

    await userEvent.click(screen.getByRole("button", { name: "Remove AA100 from favorites" }));

    expect(screen.queryByTestId("location")).not.toBeInTheDocument();
    expect(screen.queryByText("AA100")).not.toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("lfw:saved-flights") ?? "null")).toEqual([]);
  });

  it("reaches the link and the remove button as separate tab stops, and Enter on × only removes", async () => {
    const user = userEvent.setup();
    renderFavorites();
    const [board] = rows();

    await user.tab();
    expect(within(board).getByRole("link")).toHaveFocus();

    await user.tab();
    expect(within(board).getByRole("button")).toHaveFocus();

    await user.keyboard("{Enter}");

    expect(screen.queryByTestId("location")).not.toBeInTheDocument();
    expect(rows()).toHaveLength(1);
    expect(within(rows()[0]).getByRole("link")).toHaveTextContent("AA100");
  });
});
