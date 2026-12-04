export const ROLES = ["uplink", "downlink", "rotator"] as const;
export type Role = (typeof ROLES)[number];

export const VFOS = ["main", "sub", "a", "b", "current"] as const;
export type Vfo = (typeof VFOS)[number];

export const MODES = ["lsb", "usb", "cw", "cwr", "fm", "am", "data"] as const;
export type Mode = (typeof MODES)[number];

export type TrackState =
  | "idle"
  | "armed"
  | "prepositioning"
  | "tracking"
  | "parking"
  | "done"
  | "aborted";

export const ACTIVE_STATES: ReadonlySet<TrackState> = new Set<TrackState>([
  "armed",
  "prepositioning",
  "tracking",
  "parking",
]);

export type PathMode = "normal" | "overlap" | "flip";
export type TuningMode = "full" | "downlink_only" | "uplink_only" | "off";
export type MasterDial = "downlink" | "uplink" | "both";
export type PttPolicy = "never" | "manual" | "auto";
export type DeviceState = "disconnected" | "connecting" | "connected" | "faulted";
export type TransponderStatus = "active" | "inactive" | "invalid";

export interface AzEl {
  azimuth_deg: number;
  elevation_deg: number;
}

export interface Look {
  time: string;
  azimuth_deg: number;
  elevation_deg: number;
  range_km: number;
  range_rate_m_s: number;
}

export interface Pass {
  norad_id: number;
  name: string;
  aos: string;
  aos_azimuth_deg: number;
  max_time: string;
  max_elevation_deg: number;
  max_azimuth_deg: number;
  los: string;
  los_azimuth_deg: number;
  duration_s: number;
  stale: boolean;
  trackable: boolean;
  transponder_uuid: string | null;
}

export interface TrackStatus {
  state: TrackState;
  norad_id: number | null;
  name: string | null;
  aos: string | null;
  los: string | null;
  max_elevation_deg: number | null;
  rotator: string | null;
  path_mode: PathMode | null;
  crosses_stop: boolean;
  commanded: AzEl | null;
  readback: AzEl | null;
  look: Look | null;
  command_count: number;
  reason: string | null;
  pass_id: number | null;
  transponder_uuid: string | null;
  uplink: string | null;
  downlink: string | null;
  followers: string[];
  f_down_sat: number | null;
  f_up_sat: number | null;
  f_down_radio: number | null;
  f_up_radio: number | null;
  retune_count: number;
  tuning: TuningMode;
  cal_down_hz: number | null;
  cal_up_hz: number | null;
  origin: "manual" | "scheduler";
}

export interface Transponder {
  uuid: string;
  norad_id: number;
  description: string;
  kind: "transmitter" | "transceiver" | "transponder";
  uplink_low_hz: number | null;
  uplink_high_hz: number | null;
  downlink_low_hz: number | null;
  downlink_high_hz: number | null;
  uplink_mode: string | null;
  downlink_mode: string | null;
  inverting: boolean;
  baud: number | null;
  subtone_hz: number | null;
  callsign: string | null;
  status: TransponderStatus;
  source: string;
}

export interface TransponderOverride {
  uuid: string;
  description?: string | null;
  uplink_low_hz?: number | null;
  uplink_high_hz?: number | null;
  downlink_low_hz?: number | null;
  downlink_high_hz?: number | null;
  uplink_mode?: string | null;
  downlink_mode?: string | null;
  inverting?: boolean | null;
  baud?: number | null;
  subtone_hz?: number | null;
  callsign?: string | null;
  status?: TransponderStatus | null;
  cal_down_hz?: number | null;
  cal_up_hz?: number | null;
  retune_threshold_hz?: number | null;
}

export interface SatelliteConfig {
  norad_id: number;
  enabled: boolean;
  priority: number;
  min_elevation_deg: number;
  default_transponder: string | null;
  transponders: TransponderOverride[];
  cal_down_hz: number;
  cal_up_hz: number;
  device_overrides: Partial<Record<Role, string>>;
}

export interface SatelliteOut {
  norad_id: number;
  name: string;
  enabled: boolean;
  trackable: boolean;
  epoch: string | null;
  transponders: Transponder[];
  config: SatelliteConfig;
}

export interface FrequencyRange {
  low_hz: number;
  high_hz: number;
}

export interface DeviceConfig {
  name: string;
  driver: string;
  settings: Record<string, unknown>;
  roles: Role[];
  coverage: Partial<Record<Role, FrequencyRange[]>> | null;
  az_offset_deg: number;
  el_offset_deg: number;
}

export interface DeviceHealth {
  state: DeviceState;
  message: string;
  since: string;
  last_value: string | null;
}

export interface DecoderConfig {
  name: string;
  driver: string;
  enabled: boolean;
  settings: Record<string, unknown>;
}

export interface DecoderOut {
  config: DecoderConfig;
  health: DeviceHealth;
}

export interface TelemetryRecord {
  id: number;
  pass_id: number | null;
  norad_id: number | null;
  source: string;
  received_at: string;
  raw_hex: string;
  length: number;
  decoded: null;
}

export interface RadioCapabilities {
  full_duplex: boolean;
  sat_mode: boolean;
  ptt: boolean;
  vfo_readback: boolean;
  subtone: boolean;
  recording: boolean;
  modes: Mode[];
  min_step_hz: number;
  coverage: Partial<Record<Role, FrequencyRange[]>>;
}

export interface RotatorCapabilities {
  az_min_deg: number;
  az_max_deg: number;
  el_min_deg: number;
  el_max_deg: number;
  resolution_deg: number;
  has_park: boolean;
}

export interface DeviceOut {
  config: DeviceConfig;
  health: DeviceHealth;
  capabilities: RadioCapabilities | RotatorCapabilities;
}

export interface RolesConfig {
  preference: Partial<Record<Role, string[]>>;
}

export interface Reason {
  device: string | null;
  role: Role | null;
  text: string;
}

export interface Selection {
  uplink: string | null;
  downlink_primary: string | null;
  downlink_followers: string[];
  rotator: string | null;
  reasons: Reason[];
}

export interface SourceStatus {
  name: string;
  last_ok: string | null;
  last_attempt: string | null;
  last_error: string | null;
  halted: boolean;
  message: string;
  interval_s: number | null;
}

export interface SourceConfig {
  name: string;
  enabled: boolean;
  settings: Record<string, unknown>;
}

export interface Location {
  name: string;
  latitude: number;
  longitude: number;
  elevation_m: number;
}

export interface SchedulerConfig {
  auto: boolean;
  horizon_hours: number;
  lead_seconds: number;
  park_at_los: boolean;
}

export interface DeadbandBand {
  min_elevation_deg: number;
  deadband_deg: number;
}

export interface TrackerConfig {
  deadband_deg: number;
  deadband_bands: DeadbandBand[];
  flip_elevation_deg: number;
  stall_deg: number;
  stall_min_motion_deg: number;
  stall_seconds: number;
}

export interface RetuneThresholds {
  ssb_hz: number;
  cw_hz: number;
  fm_hz: number;
  digital_hz: number;
}

export interface DopplerConfig {
  tuning: TuningMode;
  master_dial: MasterDial;
  intent_threshold_hz: number;
  retune: RetuneThresholds;
  radio_retry_seconds: number;
}

export interface ServerConfig {
  bind: string;
  allowed_hosts: string[];
}

export interface Settings {
  location: Location | null;
  devices: DeviceConfig[];
  roles: RolesConfig;
  satellites: SatelliteConfig[];
  sources: SourceConfig[];
  decoders: DecoderConfig[];
  scheduler: SchedulerConfig;
  tracker: TrackerConfig;
  doppler: DopplerConfig;
  server: ServerConfig;
  ptt_policy: PttPolicy;
  tick_rate_hz: number;
}

export type ScheduleStatus = "candidate" | "queued" | "forced" | "skipped" | "running" | "done";

export interface ScheduledPass extends Pass {
  status: ScheduleStatus;
  reason: string | null;
  priority: number;
  min_elevation_deg: number;
}

export interface PassRecord {
  id: number;
  norad_id: number;
  name: string;
  transponder_uuid: string | null;
  devices: Record<string, string>;
  aos: string;
  los: string;
  max_elevation_deg: number;
  outcome: string | null;
  outcome_reason: string | null;
  command_count: number | null;
  retune_count: number | null;
  frames: number;
}

export interface FieldError {
  field: string;
  message: string;
}

export interface StationEvent {
  type: string;
  time: string;
  data: unknown;
}
