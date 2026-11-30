import type {
  FlightDirection,
  FlightLookupResponse,
  FlightsResponse,
  AirportsResponse,
  PositionResponse,
  WeatherResponse,
} from "@/types/flight";

const API_URL = import.meta.env.VITE_API_URL;

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/**
 * The message to show for a failed response.
 *
 * The app's own errors send `detail` as a string, which is shown as it is.
 * FastAPI's request validation (a 422) sends a list of problems instead, each
 * naming the rejected parameter in `loc`. Its `msg` is written for developers
 * ("String should match pattern ..."), so the parameter is named in plain
 * words instead.
 */
export function errorMessage(body: unknown, status: number): string {
  const detail =
    body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const loc: unknown = detail[0]?.loc;
    const field = Array.isArray(loc) ? loc[loc.length - 1] : undefined;
    return typeof field === "string" && field
      ? `The ${field.replaceAll("_", " ")} in this request isn't valid.`
      : "This request isn't valid.";
  }
  return `Request failed with status ${status}`;
}

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(`${API_URL}${path}`);
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    throw new ApiError(errorMessage(body, response.status), response.status);
  }
  return response.json();
}

export function getFlights(airport: string, type: FlightDirection): Promise<FlightsResponse> {
  return getJson(`/api/flights?airport=${airport}&type=${type}`);
}

export function getFlightByNumber(flightNumber: string): Promise<FlightLookupResponse> {
  return getJson(`/api/flights/lookup?flight_number=${encodeURIComponent(flightNumber)}`);
}

/** The airport's current weather report (METAR), by IATA code. 404 when it has none. */
export function getWeather(airport: string): Promise<WeatherResponse> {
  return getJson(`/api/weather?airport=${encodeURIComponent(airport)}`);
}

/** The aircraft transmitting a callsign right now, if any. */
export function getPosition(callsign: string): Promise<PositionResponse> {
  return getJson(`/api/position?callsign=${encodeURIComponent(callsign)}`);
}

/** Name and position of each known airport among `codes`; unknown codes are left out. */
export function getAirports(codes: string[]): Promise<AirportsResponse> {
  return getJson(`/api/airports?codes=${encodeURIComponent(codes.join(","))}`);
}
