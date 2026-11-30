import { ApiError } from "@/lib/api";

/**
 * Shared polling rules for the flight queries (airport boards and
 * flight-number lookups).
 *
 * The backend caches each result and says in `expires_at` when asking again
 * can first return newer data: when its cache entry expires, or for stale
 * data when the provider cooldown ends. Polling on a fixed 45 seconds against
 * a 300-second cache got the same data back six times in seven, so each query
 * now refetches once, just after that moment.
 */

/** Used when a response has no `expires_at` (one from an older backend). */
export const FALLBACK_POLL_MS = 45_000;

/**
 * Refetching exactly at the expiry can still find the old cache entry; a
 * second later it is gone.
 */
export const EXPIRY_SLACK_MS = 1_000;

/**
 * The delay is kept within these bounds. The floor stops a client whose
 * clock runs ahead of the server's (so every expiry looks past) from polling
 * in a tight loop; the ceiling stops one whose clock lags from going quiet
 * for hours. It sits above the backend's default 15-minute provider cooldown,
 * so a stale board waits the whole cooldown out.
 */
export const MIN_POLL_MS = 15_000;
export const MAX_POLL_MS = 30 * 60_000;

const MAX_RETRIES = 3;

/** A 429: the provider's quota, or this client's own allowance, is used up. */
export function isRateLimitError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 429;
}

/** Retry failures a few times, but never a 429: retrying cannot help and costs quota. */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  return !isRateLimitError(error) && failureCount < MAX_RETRIES;
}

/** Milliseconds until the next refetch for data that expires at `expiresAt`. */
export function nextRefetchDelay(expiresAt: string | undefined, now: number = Date.now()): number {
  const expiry = expiresAt ? Date.parse(expiresAt) : Number.NaN;
  if (Number.isNaN(expiry)) return FALLBACK_POLL_MS;
  const delay = expiry + EXPIRY_SLACK_MS - now;
  return Math.min(MAX_POLL_MS, Math.max(MIN_POLL_MS, delay));
}

/**
 * The `refetchInterval` for a flight query: stop after a 429 (the user can
 * still refresh by hand), otherwise wait until the data expires.
 */
export function refetchIntervalFor(
  data: { expires_at?: string } | undefined,
  error: unknown,
  now: number = Date.now(),
): number | false {
  if (isRateLimitError(error)) return false;
  return nextRefetchDelay(data?.expires_at, now);
}
