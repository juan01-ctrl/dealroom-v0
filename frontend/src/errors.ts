const OFFLINE = "Can't reach Dealroom. Check your connection and try again.";
const SERVER = "Something went wrong on our side. Try again in a moment.";

/** Words a person can act on. Server-written messages for 4xx are kept: they say what to fix. */
export function friendlyError(status: number, message?: string | null) {
  if (status === 0) return OFFLINE;
  if (status >= 500) return SERVER;
  if (status === 409) return message ?? "This changed while you were looking. Refresh to see the latest version.";
  return message ?? "That request didn't go through. Try again.";
}

export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}
