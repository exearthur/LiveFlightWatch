import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";
import {
  EXPIRY_SLACK_MS,
  FALLBACK_POLL_MS,
  MAX_POLL_MS,
  MIN_POLL_MS,
  isRateLimitError,
  nextRefetchDelay,
  refetchIntervalFor,
  shouldRetry,
} from "@/lib/polling";

const NOW = Date.parse("2026-11-29T12:00:00Z");
const SECOND = 1_000;

function inSeconds(seconds: number): string {
  return new Date(NOW + seconds * SECOND).toISOString();
}

describe("nextRefetchDelay", () => {
  it("waits until just after the data expires", () => {
    expect(nextRefetchDelay(inSeconds(300), NOW)).toBe(300 * SECOND + EXPIRY_SLACK_MS);
  });

  it("falls back to the old fixed interval when the response has no expiry", () => {
    expect(nextRefetchDelay(undefined, NOW)).toBe(FALLBACK_POLL_MS);
    expect(nextRefetchDelay("not a date", NOW)).toBe(FALLBACK_POLL_MS);
  });

  it("never polls faster than the floor, even for an expiry already past", () => {
    // A boundary hit returns the old entry again, or the client clock runs ahead.
    expect(nextRefetchDelay(inSeconds(-600), NOW)).toBe(MIN_POLL_MS);
    expect(nextRefetchDelay(inSeconds(2), NOW)).toBe(MIN_POLL_MS);
  });

  it("never waits longer than the ceiling", () => {
    expect(nextRefetchDelay(inSeconds(6 * 3600), NOW)).toBe(MAX_POLL_MS);
  });

  it("waits out a provider cooldown for stale data", () => {
    expect(nextRefetchDelay(inSeconds(900), NOW)).toBe(900 * SECOND + EXPIRY_SLACK_MS);
  });
});

describe("refetchIntervalFor", () => {
  it("stops polling after a 429", () => {
    expect(refetchIntervalFor({ expires_at: inSeconds(300) }, new ApiError("quota", 429), NOW)).toBe(
      false,
    );
  });

  it("keeps the expiry schedule after other errors", () => {
    const delay = refetchIntervalFor({ expires_at: inSeconds(60) }, new ApiError("down", 502), NOW);

    expect(delay).toBe(60 * SECOND + EXPIRY_SLACK_MS);
  });

  it("uses the fallback before any data has arrived", () => {
    expect(refetchIntervalFor(undefined, null, NOW)).toBe(FALLBACK_POLL_MS);
  });
});

describe("retries", () => {
  it("recognises only a 429 as a rate limit", () => {
    expect(isRateLimitError(new ApiError("quota", 429))).toBe(true);
    expect(isRateLimitError(new ApiError("down", 502))).toBe(false);
    expect(isRateLimitError(new Error("network"))).toBe(false);
  });

  it("retries other failures a few times but never a 429", () => {
    expect(shouldRetry(0, new ApiError("down", 502))).toBe(true);
    expect(shouldRetry(2, new ApiError("down", 502))).toBe(true);
    expect(shouldRetry(3, new ApiError("down", 502))).toBe(false);
    expect(shouldRetry(0, new ApiError("quota", 429))).toBe(false);
  });
});
