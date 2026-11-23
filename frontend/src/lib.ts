export type View = "Today" | "Live view" | "Monitors" | "Memories" | "Messages";
// New art must bypass browser/Cloudflare caches of the earlier rejected PNGs.
export const companionImage = (scene: string) =>
  `/media/companions/${scene}.png?v=stills-20261009-v4`;
// The logo is served at /media/mascot.png and is long-cached, so it needs its
// own version too; otherwise the retired artwork keeps showing on the loading screen.
export const mascotImage = "/media/mascot.png?v=mascot-20261009-v2";
export interface Status {
  device_name: string;
  owner_name: string;
  timezone: string;
  connected: boolean;
  camera_enabled: boolean;
  frame_age_s: number | null;
  observed_at: string | null;
  resolution: string | null;
  frames_received: number;
  state: string;
  database_connected: boolean;
  database_error: string;
  vision_configured: boolean;
  relay_connected: boolean;
  last_error: string;
  revision: number;
  snapshots_enabled: boolean;
  snapshot_hours: number;
  sensors?: { rfid: boolean; sonar: boolean };
  proximity?: { distance_cm: number; ultrasonic_near: boolean } | null;
  last_tap?: { uid: string; action: string } | null;
}
export function sensorSummary(status?: Status) {
  const parts = [];
  if (status?.proximity) parts.push(`${status.proximity.distance_cm} cm`);
  if (status?.last_tap)
    parts.push(`card ${status.last_tap.uid} (${status.last_tap.action})`);
  if (parts.length) return parts.join(" · ");
  return status?.sensors?.rfid ? "RFID reader ready" : "RC522 + HC-SR04 (optional)";
}
export interface Watch {
  id: string;
  instruction: string;
  enabled: boolean;
  keywords: string[];
  active: boolean;
  flash_light: boolean;
  call_me: boolean;
}
export interface Memory {
  id: string;
  description: string;
  change_description: string;
  observed_at: string;
  previous_observed_at: string | null;
  kind: string;
  saved: boolean;
  has_snapshot?: boolean;
  metadata: { elapsed_seconds?: number };
}
export const snapshotImage = (id: string) =>
  `/api/observations/${id}/snapshot.jpg`;
export interface Message {
  role: "user" | "assistant";
  content: string;
  created_at?: string;
}
export interface Notice {
  id: string;
  status: string;
  created_at: string;
  error: string | null;
  payload: { description?: string };
}
export interface Dashboard {
  status: Status;
  watches: Watch[];
  observations: Memory[];
  messages: Message[];
  stats: { memories: number; watches: number; notifications: number };
  notifications: Notice[];
}

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new ApiError(
      typeof body.detail === "string"
        ? body.detail
        : `Request failed (${response.status})`,
      response.status,
    );
  }
  return response.json();
}

export function post<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: "POST", body: JSON.stringify(body) });
}
