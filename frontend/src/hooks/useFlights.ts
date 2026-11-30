import { useQuery } from "@tanstack/react-query";

import { getFlights } from "@/lib/api";
import { refetchIntervalFor, shouldRetry } from "@/lib/polling";
import type { FlightDirection } from "@/types/flight";

const IATA_CODE_PATTERN = /^[A-Za-z]{3}$/;

/** An airport board, refetched when the backend says its data expires (see lib/polling). */
export function useFlights(airport: string, type: FlightDirection) {
  return useQuery({
    queryKey: ["flights", airport.toUpperCase(), type],
    queryFn: () => getFlights(airport.toUpperCase(), type),
    enabled: IATA_CODE_PATTERN.test(airport),
    retry: shouldRetry,
    refetchInterval: (query) => refetchIntervalFor(query.state.data, query.state.error),
  });
}
