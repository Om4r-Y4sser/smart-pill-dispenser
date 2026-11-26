
import { apiRequest } from "./api.services";

export interface DeviceSlot {
  slot: number;
  motor: number;
  state: string;
  reason: string;
  updated_at: string;
  cycles_since_recovery: number;
  ready: boolean;
  position_basis: string;
  calibrated: boolean;
  steps_per_revolution: number;
  pill_sensor: boolean;
}

export interface DeviceHardware {
  mode: string;
  available: boolean;
  configured: boolean;
  simulated: boolean;
  state: string;
  active_slot: number | null;
  position_feedback: boolean;
  position_basis: string;
  pill_sensor_available: boolean;
  error: string | null;
  slots: Record<string, DeviceSlot>;
}

export interface DeviceStatus {
  status: string;
  current_slot: number | null;
  last_operation: string | null;
  stored_status: string;
  operational: boolean;
  hardware_mode: string;
  slots: Record<string, DeviceSlot>;
  hardware: DeviceHardware;
  hardware_error: string | null;
}

export interface DeviceHealth {
  backend: string;
  status: string;
  device_available: boolean;
  device_status: string;
  hardware_mode: string;
  slots_ready: Record<string, boolean>;
  note: string;
}

export interface DeviceScheduler {
  running: boolean;
  timezone: string;
  job_count: number;
  jobs: unknown[];
}

export const deviceService = {
  getStatus: () => apiRequest<DeviceStatus>("/api/device/status"),
  getHealth: () => apiRequest<DeviceHealth>("/api/device/health"),
  getScheduler: () =>
  apiRequest<DeviceScheduler>("/api/device/scheduler"),
};
