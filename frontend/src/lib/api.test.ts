import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  errorMessage,
  getAirports,
  getFlightByNumber,
  getFlights,
  getPosition,
  getWeather,
} from "@/lib/api";
import type { FlightsResponse } from "@/types/flight";

function mockFetchOnce(response: {
  ok: boolean;
  status?: number;
  json: () => Promise<unknown>;
}) {
  const fetchMock = vi.fn().mockResolvedValue(response);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("getFlights", () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("requests the flights endpoint with the airport and type in the query string", async () => {
    const sample: FlightsResponse = {
      airport: "JFK",
      type: "departures",
      fetched_at: "2026-01-01T00:00:00Z",
      cached: false,
      flights: [],
    };
    const fetchMock = mockFetchOnce({ ok: true, status: 200, json: async () => sample });

    await getFlights("JFK", "departures");

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [requestedUrl] = fetchMock.mock.calls[0];
    expect(String(requestedUrl)).toContain("/api/flights?airport=JFK&type=departures");
  });

  it("resolves with the parsed JSON body on a 2xx response", async () => {
    const sample: FlightsResponse = {
      airport: "LAX",
      type: "arrivals",
      fetched_at: "2026-01-01T00:00:00Z",
      cached: true,
      flights: [],
    };
    mockFetchOnce({ ok: true, status: 200, json: async () => sample });

    const result = await getFlights("LAX", "arrivals");

    expect(result).toEqual(sample);
  });

  it("throws an Error using the response's detail message on a non-2xx response", async () => {
    mockFetchOnce({
      ok: false,
      status: 404,
      json: async () => ({ detail: "Airport not found" }),
    });

    await expect(getFlights("ZZZ", "departures")).rejects.toThrow("Airport not found");
  });

  it("falls back to a generic message when the error body isn't parseable JSON", async () => {
    mockFetchOnce({
      ok: false,
      status: 500,
      json: async () => {
        throw new SyntaxError("Unexpected end of JSON input");
      },
    });

    await expect(getFlights("JFK", "departures")).rejects.toThrow(
      "Request failed with status 500",
    );
  });

  it("falls back to a generic message when the error body has no detail field", async () => {
    mockFetchOnce({
      ok: false,
      status: 502,
      json: async () => ({}),
    });

    await expect(getFlights("JFK", "departures")).rejects.toThrow(
      "Request failed with status 502",
    );
  });
});

// Bodies as the backend sends them, captured from FastAPI's request validation
// and from the app's own error handlers.
const invalidAirport = {
  detail: [
    {
      type: "string_pattern_mismatch",
      loc: ["query", "airport"],
      msg: "String should match pattern '^[A-Za-z]{3}$'",
      input: "ZZZZ",
      ctx: { pattern: "^[A-Za-z]{3}$" },
    },
  ],
};
const invalidFlightNumber = {
  detail: [
    {
      type: "string_pattern_mismatch",
      loc: ["query", "flight_number"],
      msg: "String should match pattern '^[A-Za-z]{2,3}[0-9]{1,4}[A-Za-z]?$'",
      input: "12",
    },
  ],
};

describe("errorMessage", () => {
  it("shows a string detail as it is", () => {
    expect(errorMessage({ detail: "Give between 1 and 10 airport codes." }, 422)).toBe(
      "Give between 1 and 10 airport codes.",
    );
    const unknownAirport = {
      detail: "No airport with the IATA code ZZZ is known.",
      code: "unknown_airport",
    };
    expect(errorMessage(unknownAirport, 404)).toBe("No airport with the IATA code ZZZ is known.");
  });

  it("names the rejected parameter of a FastAPI validation error in plain words", () => {
    expect(errorMessage(invalidAirport, 422)).toBe("The airport in this request isn't valid.");
    expect(errorMessage(invalidFlightNumber, 422)).toBe(
      "The flight number in this request isn't valid.",
    );
  });

  it("falls back to a general validation message when no parameter is named", () => {
    expect(errorMessage({ detail: [] }, 422)).toBe("This request isn't valid.");
    expect(errorMessage({ detail: [{ msg: "Field required" }] }, 422)).toBe(
      "This request isn't valid.",
    );
  });

  it("falls back to the status for a missing, empty or unexpected detail", () => {
    expect(errorMessage(null, 500)).toBe("Request failed with status 500");
    expect(errorMessage({}, 502)).toBe("Request failed with status 502");
    expect(errorMessage({ detail: "  " }, 502)).toBe("Request failed with status 502");
    expect(errorMessage({ detail: { reason: "?" } }, 400)).toBe("Request failed with status 400");
    expect(errorMessage("not json", 503)).toBe("Request failed with status 503");
  });

  it("never produces [object Object]", () => {
    for (const body of [invalidAirport, { detail: {} }, { detail: [{}] }, { detail: [null] }]) {
      expect(errorMessage(body, 422)).not.toContain("[object Object]");
    }
  });
});

describe("API error handling", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const fetchers: Array<[string, () => Promise<unknown>]> = [
    ["getFlights", () => getFlights("ZZZZ", "departures")],
    ["getFlightByNumber", () => getFlightByNumber("12")],
    ["getWeather", () => getWeather("ZZZZ")],
    ["getPosition", () => getPosition("?")],
    ["getAirports", () => getAirports(["ZZZZ"])],
  ];

  it.each(fetchers)("%s turns a validation 422 into a readable ApiError", async (_, call) => {
    mockFetchOnce({ ok: false, status: 422, json: async () => invalidAirport });

    const error = await call().catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(422);
    expect((error as ApiError).message).toBe("The airport in this request isn't valid.");
  });

  it("keeps a lookup's string detail, such as a 429's", async () => {
    mockFetchOnce({
      ok: false,
      status: 429,
      json: async () => ({
        detail: "Too many requests from your network. Please wait a little and try again.",
        code: "client_rate_limited",
      }),
    });

    await expect(getFlightByNumber("AA100")).rejects.toMatchObject({
      status: 429,
      message: "Too many requests from your network. Please wait a little and try again.",
    });
  });
});
