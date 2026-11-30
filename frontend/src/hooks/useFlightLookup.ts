import { useQuery } from "@tanstack/react-query";

import { getFlightByNumber } from "@/lib/api";
import { refetchIntervalFor, shouldRetry } from "@/lib/polling";

const FLIGHT_NUMBER_PATTERN = /^[A-Za-z]{2,3}[0-9]{1,4}[A-Za-z]?$/;

/** A flight-number lookup, refetched when the backend says its data expires (see lib/polling). */
export function useFlightLookup(flightNumber: string) {
  return useQuery({
    queryKey: ["flight-lookup", flightNumber.toUpperCase()],
    queryFn: () => getFlightByNumber(flightNumber.toUpperCase()),
    enabled: FLIGHT_NUMBER_PATTERN.test(flightNumber),
    retry: shouldRetry,
    refetchInterval: (query) => refetchIntervalFor(query.state.data, query.state.error),
  });
}
