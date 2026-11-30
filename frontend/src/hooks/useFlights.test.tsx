import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getFlightByNumber, getFlights } from "@/lib/api";
import { useFlightLookup } from "@/hooks/useFlightLookup";
import { useFlights } from "@/hooks/useFlights";
import { EXPIRY_SLACK_MS, FALLBACK_POLL_MS } from "@/lib/polling";
import type { FlightsResponse } from "@/types/flight";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    getFlights: vi.fn(),
    getFlightByNumber: vi.fn(),
  };
});

const mockedGetFlights = vi.mocked(getFlights);

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: 0,
      },
    },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

const sampleResponse: FlightsResponse = {
  airport: "JFK",
  type: "departures",
  fetched_at: "2026-01-01T00:00:00Z",
  cached: false,
  flights: [],
};

describe("useFlights", () => {
  beforeEach(() => {
    mockedGetFlights.mockReset();
  });

  it("does not fetch when the airport code is not a valid 3-letter IATA code", async () => {
    const { result } = renderHook(() => useFlights("JF", "departures"), {
      wrapper: createWrapper(),
    });

    expect(result.current.fetchStatus).toBe("idle");
    expect(result.current.data).toBeUndefined();
    expect(mockedGetFlights).not.toHaveBeenCalled();
  });

  it("does not fetch when the airport code is empty", () => {
    const { result } = renderHook(() => useFlights("", "arrivals"), {
      wrapper: createWrapper(),
    });

    expect(mockedGetFlights).not.toHaveBeenCalled();
    expect(result.current.data).toBeUndefined();
  });

  it("fetches with the uppercased airport code once it is a valid IATA code", async () => {
    mockedGetFlights.mockResolvedValue(sampleResponse);

    const { result } = renderHook(() => useFlights("jfk", "departures"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockedGetFlights).toHaveBeenCalledWith("JFK", "departures");
    expect(result.current.data).toEqual(sampleResponse);
  });

  it("passes the requested direction through to getFlights", async () => {
    mockedGetFlights.mockResolvedValue({ ...sampleResponse, type: "arrivals" });

    const { result } = renderHook(() => useFlights("LAX", "arrivals"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(mockedGetFlights).toHaveBeenCalledWith("LAX", "arrivals");
  });

  it(
    "surfaces an error when getFlights rejects",
    async () => {
      mockedGetFlights.mockRejectedValue(new Error("Airport not found"));

      const { result } = renderHook(() => useFlights("ZZZ", "departures"), {
        wrapper: createWrapper(),
      });

      // A non-rate-limited error retries up to 3 times with exponential
      // backoff (real behavior, baked into useFlights) before isError flips,
      // so this needs a longer-than-default wait.
      await waitFor(() => expect(result.current.isError).toBe(true), { timeout: 10_000 });

      expect(result.current.error).toBeInstanceOf(Error);
      expect((result.current.error as Error).message).toBe("Airport not found");
    },
    10_000,
  );
});

describe("polling on the data's expiry", () => {
  const NOW = new Date("2026-11-29T12:00:00Z");
  const mockedLookup = vi.mocked(getFlightByNumber);

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    mockedGetFlights.mockReset();
    mockedLookup.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  async function elapse(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }

  const expiringIn = (ms: number) => new Date(NOW.getTime() + ms).toISOString();

  it("refetches an airport board just after the backend says it expires, not before", async () => {
    mockedGetFlights.mockResolvedValue({ ...sampleResponse, expires_at: expiringIn(300_000) });
    renderHook(() => useFlights("JFK", "departures"), { wrapper: createWrapper() });
    await elapse(0);
    expect(mockedGetFlights).toHaveBeenCalledTimes(1);

    // The old fixed 45-second poll would have fired six times by now.
    await elapse(300_000 + EXPIRY_SLACK_MS - 1);
    expect(mockedGetFlights).toHaveBeenCalledTimes(1);

    await elapse(1);
    expect(mockedGetFlights).toHaveBeenCalledTimes(2);
  });

  it("refetches a flight-number lookup on its expiry too", async () => {
    mockedLookup.mockResolvedValue({
      flight_number: "AA100",
      fetched_at: NOW.toISOString(),
      cached: false,
      flights: [],
      expires_at: expiringIn(120_000),
    });
    renderHook(() => useFlightLookup("AA100"), { wrapper: createWrapper() });
    await elapse(0);

    await elapse(120_000 + EXPIRY_SLACK_MS - 1);
    expect(mockedLookup).toHaveBeenCalledTimes(1);
    await elapse(1);
    expect(mockedLookup).toHaveBeenCalledTimes(2);
  });

  it("keeps the old interval for a response without an expiry", async () => {
    mockedGetFlights.mockResolvedValue(sampleResponse);
    renderHook(() => useFlights("JFK", "departures"), { wrapper: createWrapper() });
    await elapse(0);

    await elapse(FALLBACK_POLL_MS);

    expect(mockedGetFlights).toHaveBeenCalledTimes(2);
  });
});

