
"use client";

import { useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Cpu,
  Gauge,
  HeartPulse,
  RotateCcw,
  ShieldAlert,
  Wifi,
  WifiOff,
  Zap,
  Clock,
  Settings2,
  Pill,
} from "lucide-react";
import {
  deviceService,
  type DeviceStatus,
  type DeviceHealth,
  type DeviceScheduler,
} from "@/services/device.service";
import {
  medicationService,
  type Medication,
} from "@/services/medication.services";  
type Motor = {
  slot: number;
  medication: string;
  motor: string;
  driver: string;
  status: string;
};

const initialMotors: Motor[] = [
  {
    slot: 1,
    medication: "Vitamin D",
    motor: "28BYJ-48",
    driver: "ULN2003",
    status: "Not Configured",
  },
  {
    slot: 2,
    medication: "Omega 3",
    motor: "28BYJ-48",
    driver: "ULN2003",
    status: "Not Configured",
  },
  {
    slot: 3,
    medication: "Magnesium",
    motor: "28BYJ-48",
    driver: "ULN2003",
    status: "Not Configured",
  },
];

export default function DevicePage() {
  const [deviceStatus, setDeviceStatus] =
  useState<DeviceStatus | null>(null);
  const [health, setHealth] = useState<DeviceHealth | null>(null);
  const [scheduler, setScheduler] =
  useState<DeviceScheduler | null>(null);

const [loading, setLoading] = useState(true);
const [apiError, setApiError] = useState<string | null>(null);
const [medications, setMedications] = useState<Medication[]>([]);

useEffect(() => {
  let active = true;

  const fetchDeviceStatus = async () => {
    try {
      setLoading(true);
      setApiError(null);

     const [
  statusData,
  healthData,
  schedulerData,
  medicationsData,
] = await Promise.all([
  deviceService.getStatus(),
  deviceService.getHealth(),
  deviceService.getScheduler(),
  medicationService.getAll(),
]);

if (active) {
  setDeviceStatus(statusData);
  setHealth(healthData);
  setScheduler(schedulerData);
  setMedications(medicationsData);
}
    } catch (error) {
      if (active) {
        setApiError(
          error instanceof Error
            ? error.message
            : "Failed to connect to the backend"
        );
      }
    } finally {
      if (active) {
        setLoading(false);
      }
    }
  };

  fetchDeviceStatus();

  return () => {
    active = false;
  };
}, []);

const motors: Motor[] = deviceStatus
  ? Object.values(deviceStatus.slots)
      .sort((a, b) => a.slot - b.slot)
      .map((slot) => {
        const medication = medications.find(
          (item) => item.slot === slot.slot && item.active
        );

        return {
          slot: slot.slot,
          medication: medication?.name ?? "No medication assigned",
          motor: "28BYJ-48",
          driver: "ULN2003",
          status: slot.state,
        };
      })
  : [];
const [emergencyStop, setEmergencyStop] = useState(false);

  const getMotorStyle = (status: string) => {
  if (status === "ready") {
    return "bg-emerald-50 text-emerald-700";
  }

  if (status === "error" || status === "failed") {
    return "bg-red-50 text-red-600";
  }

  return "bg-gray-100 text-gray-600";
};

  return (
    <div className="space-y-8">
      {/* Page Heading */}
      <div>
        <div className="flex items-center gap-2 text-sm text-[#d22b62] font-semibold mb-2">
          <Activity size={17} />
          <span>Hardware Control Center</span>
        </div>

        <h1 className="text-3xl font-bold text-gray-800">
          Device Monitoring
        </h1>

        <p className="text-gray-500 mt-2">
          Monitor your dispenser, motors, scheduler, and hardware status.
        </p>
      </div>

      {/* Demo Notice */}
      {apiError && (
  <div className="p-4 rounded-xl bg-red-50 border border-red-200 text-red-700">
    <p className="font-semibold">Backend Connection Failed</p>
    <p className="text-sm mt-1">{apiError}</p>
  </div>
)}
      <div className="flex items-start gap-3 p-4 rounded-2xl border border-amber-200 bg-amber-50">
  <AlertTriangle
    size={21}
    className="text-amber-600 shrink-0 mt-0.5"
  />
  <div>
    <p className="font-semibold text-amber-800 text-sm">
      Hardware Simulation Mode
    </p>
    <p className="text-sm text-amber-700 mt-1">
      Backend is connected successfully, but the dispenser is
      currently running in mock mode. No physical motors are
      being controlled.
    </p>
  </div>
</div>

      {/* Main Device Status */}
      <div className="bg-white rounded-2xl border border-[#eeeef3] shadow-sm p-6">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-5">
          <div className="flex items-center gap-4">
            <div className="w-14 h-14 rounded-2xl bg-[#fce8ef] flex items-center justify-center">
              <Cpu size={29} className="text-[#d22b62]" />
            </div>

            <div>
              <h2 className="text-xl font-bold text-gray-800">
                Smart Pill Dispenser
              </h2>
              <p className="text-sm text-gray-500 mt-1">
                Raspberry Pi 5 · Main Controller
              </p>
            </div>
          </div>

          <span
  className={`inline-flex items-center gap-2 px-4 py-2 rounded-full text-sm font-semibold w-fit ${
    deviceStatus
      ? "bg-emerald-50 text-emerald-700"
      : "bg-red-50 text-red-600"
  }`}
>
  {deviceStatus ? <Wifi size={16} /> : <WifiOff size={16} />}

  {loading
    ? "Connecting..."
    : deviceStatus
      ? "API Connected"
      : "Connection Failed"}
</span>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 mt-7">
          <div className="bg-[#faf9fc] rounded-xl p-4">
            <div className="flex items-center gap-2 text-gray-500 text-sm">
              <HeartPulse size={17} />
              Health Status
            </div>
            {loading
  ? "Loading..."
  : health
    ? health.status === "ok"
      ? "Healthy"
      : health.status
    : "Unavailable"}
          </div>

          <div className="bg-[#faf9fc] rounded-xl p-4">
            <div className="flex items-center gap-2 text-gray-500 text-sm">
              <Clock size={17} />
              Scheduler
            </div>
            <p className="text-lg font-bold text-gray-700 mt-2">
              {loading
  ? "Loading..."
  : scheduler
    ? scheduler.running
      ? `Running (${scheduler.job_count} jobs)`
      : "Stopped"
    : "Unavailable"}
            </p>
          </div>

          <div className="bg-[#faf9fc] rounded-xl p-4">
            <div className="flex items-center gap-2 text-gray-500 text-sm">
              <Gauge size={17} />
              Hardware
            </div>
            <p className="text-lg font-bold text-gray-700 mt-2">
              {loading
  ? "Loading..."
  : deviceStatus?.hardware_mode === "mock"
    ? "Simulation Mode"
    : deviceStatus?.hardware_mode ?? "Unknown"}
            </p>
          </div>
        </div>
      </div>

      {/* Motor Status */}
      <div>
        <div className="flex items-center justify-between mb-5">
          <div>
            <h2 className="text-xl font-bold text-gray-800">
              Motor & Container Status
            </h2>
            <p className="text-sm text-gray-500 mt-1">
              Three independent medication dispensing slots.
            </p>
          </div>

          <span className="text-sm text-gray-400">
            3 Slots
          </span>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
          {motors.map((motor) => (
            <div
              key={motor.slot}
              className="bg-white rounded-2xl border border-[#eeeef3] shadow-sm p-5"
            >
              <div className="flex items-center justify-between">
                <div className="w-11 h-11 rounded-xl bg-[#fce8ef] flex items-center justify-center">
                  <Pill size={22} className="text-[#d22b62]" />
                </div>

                <span
                  className={`px-3 py-1.5 rounded-full text-xs font-semibold ${getMotorStyle(
                    motor.status
                  )}`}
                >
                  {motor.status}
                </span>
              </div>

              <h3 className="text-lg font-bold text-gray-800 mt-4">
                Container {motor.slot}
              </h3>

              <p className="text-sm text-gray-500 mt-1">
                {motor.medication}
              </p>

              <div className="border-t border-gray-100 mt-5 pt-4 space-y-3">
                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">Motor</span>
                  <span className="font-medium text-gray-700">
                    {motor.motor}
                  </span>
                </div>

                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">Driver</span>
                  <span className="font-medium text-gray-700">
                    {motor.driver}
                  </span>
                </div>

                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">GPIO Config</span>
                  <span className="font-medium text-gray-500">
                    Not Set
                  </span>
                </div>
              </div>

              <button
                disabled
                className="w-full mt-5 flex items-center justify-center gap-2 py-2.5 rounded-xl bg-gray-100 text-gray-400 text-sm font-semibold cursor-not-allowed"
              >
                <RotateCcw size={16} />
                Recover Slot
              </button>
            </div>
          ))}
        </div>
      </div>

      {/* Safety Controls */}
      <div className="bg-white rounded-2xl border border-[#eeeef3] shadow-sm p-6">
        <div className="flex items-center gap-3 mb-5">
          <div className="w-11 h-11 rounded-xl bg-red-50 flex items-center justify-center">
            <ShieldAlert size={23} className="text-red-500" />
          </div>

          <div>
            <h2 className="text-xl font-bold text-gray-800">
              Safety Controls
            </h2>
            <p className="text-sm text-gray-500 mt-1">
              Emergency controls for the dispenser.
            </p>
          </div>
        </div>

        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-5 p-4 rounded-xl bg-[#faf9fc]">
          <div>
            <p className="font-semibold text-gray-800">
              Emergency Stop
            </p>
            <p className="text-sm text-gray-500 mt-1">
              Stop all motor activity when connected to the device.
            </p>
          </div>

          <button
            disabled
            onClick={() => setEmergencyStop(!emergencyStop)}
            className="flex items-center justify-center gap-2 px-5 py-3 rounded-xl bg-gray-200 text-gray-500 font-semibold cursor-not-allowed"
          >
            <Zap size={18} />
            Emergency Stop
          </button>
        </div>

        <p className="text-xs text-gray-400 mt-4">
          Safety commands are disabled until a live backend connection
          is established. Do not rely on this interface as a physical
          emergency stop.
        </p>
      </div>

      {/* Connection Information */}
      <div className="bg-white rounded-2xl border border-[#eeeef3] shadow-sm p-6">
        <div className="flex items-center gap-3 mb-4">
          <Settings2 size={21} className="text-[#d22b62]" />
          <h2 className="text-lg font-bold text-gray-800">
            Connection Information
          </h2>
        </div>

        <div className="space-y-4">
          <div className="flex justify-between gap-4 text-sm">
            <span className="text-gray-500">Backend API</span>
            <span className="font-medium text-gray-700">
              http://localhost:8000
            </span>
          </div>

          <div className="flex justify-between gap-4 text-sm">
            <span className="text-gray-500">WebSocket</span>
            <span className="font-medium text-gray-700">
              ws://localhost:8000/ws/device
            </span>
          </div>

          <div className="flex justify-between gap-4 text-sm">
            <span className="text-gray-500">Connection</span>
            <span className="font-semibold text-gray-500">
              Not Connected
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
