
"use client";
import { dosesService } from "@/services/doses.services";
import type { Dose } from "@/services/doses.services";
import {
  Pill,
  Clock,
  CalendarDays,
  Activity,
  CheckCircle2,
  AlertCircle,
  ArrowUpRight,
  MoreHorizontal,
} from "lucide-react";
import { useEffect, useState } from "react";
import { medicationService } from "@/services/medication.services";
import { schedulesService } from "@/services/schedules.services";
import { deviceService } from "@/services/device.service";

import type { Medication } from "@/services/medication.services";
import type { Schedule } from "@/services/schedules.services";
import type {
  DeviceHealth,
  DeviceStatus,
} from "@/services/device.service";



export default function DashboardPage() {
  const [today, setToday] = useState<Date | null>(null);
  const [medications, setMedications] = useState<Medication[]>([]);
const [schedules, setSchedules] = useState<Schedule[]>([]);
console.log("Dashboard schedules:", schedules);
const [deviceHealth, setDeviceHealth] = useState<DeviceHealth | null>(null);
const [deviceStatus, setDeviceStatus] = useState<DeviceStatus | null>(null);

const [loading, setLoading] = useState(true);
const [error, setError] = useState<string | null>(null);
const [doses, setDoses] = useState<Dose[]>([]);
useEffect(() => {
  async function loadDashboard() {
    try {
      setLoading(true);
      setError(null);

      const [
  medicationsData,
  schedulesData,
  healthData,
  statusData,
  dosesData,
] = await Promise.all([
  medicationService.getAll(),
  schedulesService.getAll(),
  deviceService.getHealth(),
  deviceService.getStatus(),
  dosesService.getAll(),
]);

setMedications(medicationsData);
setSchedules(schedulesData);
setDeviceHealth(healthData);
setDeviceStatus(statusData);
setDoses(dosesData);

      setMedications(medicationsData);
      setSchedules(schedulesData);
      setDeviceHealth(healthData);
      setDeviceStatus(statusData);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Failed to load dashboard data"
      );
    } finally {
      setLoading(false);
    }
  }

  loadDashboard();
}, []);
useEffect(() => {
  setToday(new Date());
}, []);


  return (
    <div className="space-y-8">
      {error && (
  <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-600">
    Failed to load dashboard data: {error}
  </div>
)}
      <section className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
        <div>
          <p className="text-sm font-medium text-[#d22b62]">Welcome Back!</p>
          <h1 className="mt-1 text-3xl font-bold text-gray-900">
            Your Health Dashboard
          </h1>
          <p className="mt-2 text-sm text-gray-400">
            Manage your medications and monitor your dispenser.
          </p>
        </div>

        <div className="flex items-center gap-2 rounded-xl border border-gray-100 bg-white px-4 py-3 text-sm text-gray-600 shadow-sm">
          <CalendarDays size={18} className="text-[#d22b62]" />
          {today
  ? today.toLocaleDateString("en-US", {
      weekday: "long",
      month: "short",
      day: "numeric",
      year: "numeric",
    })
  : "Loading date..."}
        </div>
      </section>

      <section className="grid grid-cols-1 gap-5 sm:grid-cols-2 xl:grid-cols-4">
  <StatCard
    title="Total Medications"
    value={loading ? "..." : String(medications.length)}
    subtitle="Across 3 slots"
    icon={Pill}
  />

  <StatCard
    title="Today's Doses"
    value={loading ? "..." : String(schedules.filter((schedule) =>
      schedule.enabled &&
      schedule.days.includes(new Date().getDay())
    ).length)}
    subtitle="Scheduled doses"
    icon={CalendarDays}
  />

  <StatCard
  title="Doses Taken"
  value={
    loading
      ? "..."
      : String(
          doses.filter((dose) => dose.status === "taken").length
        )
  }
  subtitle="Confirmed doses"
  icon={CheckCircle2}
/>

  <StatCard
    title="Device Status"
    value={
      loading
        ? "..."
        : deviceHealth?.status === "ok"
          ? "Online"
          : "Offline"
    }
    subtitle="Backend connection"
    icon={Activity}
  />
</section>

      <section>
        <div className="mb-5 flex items-center justify-between">
          <div>
            <h2 className="text-xl font-bold text-gray-900">Medication Slots</h2>
            <p className="mt-1 text-sm text-gray-400">
              Overview of your three dispenser containers
            </p>
          </div>
          <button className="flex items-center gap-1 text-sm font-semibold text-[#d22b62]">
            View All <ArrowUpRight size={16} />
          </button>
        </div>

        <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
  {[1, 2, 3].map((slotId) => {
    const medication = medications.find(
      (item) => item.slot === slotId
    );

    return (
      <div
        key={slotId}
        className="rounded-2xl border border-gray-100 bg-white p-5 shadow-sm transition hover:-translate-y-1 hover:shadow-md"
      >
        <div className="flex items-center justify-between">
          <div className="rounded-xl bg-pink-100 p-3 text-[#d22b62]">
            <Pill size={23} />
          </div>
          <button className="text-gray-400">
            <MoreHorizontal size={22} />
          </button>
        </div>

        <p className="mt-5 text-xs font-semibold uppercase tracking-wider text-gray-400">
          Container {slotId}
        </p>

        <h3 className="mt-1 text-lg font-bold text-gray-900">
          {medication?.name || "Empty Container"}
        </h3>

        <p className="mt-1 text-sm text-gray-500">
          {medication
            ? `${medication.quantity_per_dose} pills per dose`
            : "No medication assigned"}
        </p>

        <div className="mt-5 flex items-center justify-between border-t border-gray-100 pt-4">
          <span className="flex items-center gap-2 text-sm text-gray-500">
            <Clock size={15} />
            {medication ? "Assigned" : "Available"}
          </span>

          <span className={`rounded-full px-3 py-1 text-xs font-semibold ${
            medication?.active
              ? "bg-green-50 text-green-600"
              : "bg-gray-100 text-gray-500"
          }`}>
            {medication
              ? medication.active ? "Loaded" : "Paused"
              : "Empty"}
          </span>
        </div>
      </div>
    );
  })}
</div>
      </section>

      <section className="grid grid-cols-1 gap-6 xl:grid-cols-3">
        <div className="rounded-2xl border border-gray-100 bg-white p-6 shadow-sm xl:col-span-2">
          <div className="mb-6 flex items-center justify-between">
            <div>
              <h2 className="text-xl font-bold text-gray-900">Today's Schedule</h2>
              <p className="mt-1 text-sm text-gray-400">Your daily medication timeline</p>
            </div>
            <Clock className="text-[#d22b62]" size={22} />
          </div>

          <div className="space-y-5">
  {schedules
    .filter((schedule) => {
  const currentDate = new Date();
  const todayDate = new Date(
    currentDate.getFullYear(),
    currentDate.getMonth(),
    currentDate.getDate()
  );

  const startDate = new Date(`${schedule.start_date}T00:00:00`);
  const endDate = new Date(`${schedule.end_date}T23:59:59`);

  return (
    schedule.enabled &&
    schedule.days.includes(currentDate.getDay()) &&
    todayDate >= startDate &&
    todayDate <= endDate
  );
})
    .sort((a, b) => a.time.localeCompare(b.time))
    .map((schedule, index, todaySchedules) => {
      const medication = medications.find(
        (item) => item.id === schedule.medication_id
      );

      return (
        <div key={schedule.id} className="flex gap-4">
          <div className="w-20 shrink-0 pt-2 text-sm font-semibold text-gray-400">
            {schedule.time}
          </div>

          <div className="relative flex flex-1 gap-4 rounded-xl bg-[#f9f8fc] p-4">
            {index !== todaySchedules.length - 1 && (
              <div className="absolute -bottom-5 left-6 h-5 border-l border-dashed border-gray-200" />
            )}

            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-pink-100 text-[#d22b62]">
              <Pill size={21} />
            </div>

            <div className="min-w-0 flex-1">
              <h3 className="font-bold text-gray-900">
                {medication?.name || "Unknown Medication"}
              </h3>
              <p className="mt-1 text-xs text-gray-400">
                {medication
                  ? `${medication.quantity_per_dose} pills · Container ${medication.slot}`
                  : "Medication details unavailable"}
              </p>
            </div>

            <span className="h-fit rounded-full bg-orange-50 px-3 py-1 text-xs font-semibold text-orange-600">
              Scheduled
            </span>
          </div>
        </div>
      );
    })}

  {!loading &&
    schedules.filter((schedule) => {
  const currentDate = new Date();
  const todayDate = new Date(
    currentDate.getFullYear(),
    currentDate.getMonth(),
    currentDate.getDate()
  );

  const startDate = new Date(`${schedule.start_date}T00:00:00`);
  const endDate = new Date(`${schedule.end_date}T23:59:59`);

  return (
    schedule.enabled &&
    schedule.days.includes(currentDate.getDay()) &&
    todayDate >= startDate &&
    todayDate <= endDate
  );
}).length === 0 && (
      <p className="py-8 text-center text-sm text-gray-400">
        No scheduled medications for today.
      </p>
    )}
</div>
        </div>

        <div className="rounded-2xl bg-[#d22b62] p-6 text-white shadow-lg shadow-pink-100">
          <div className="flex items-center justify-between">
            <h2 className="text-lg font-bold">Device Overview</h2>
            <Activity size={22} />
          </div>

          <div className="mt-8 flex items-center gap-3 rounded-xl bg-white/15 p-4">
            <div className="rounded-full bg-white/20 p-2">
              <CheckCircle2 size={22} />
            </div>
            <div>
              <p className="font-bold">
  {loading
    ? "Checking Device..."
    : deviceHealth?.status === "ok"
      ? "Backend Connected"
      : "Device Unavailable"}
</p>

<p className="text-xs text-pink-100">
  {deviceHealth?.hardware_mode === "mock"
    ? "Simulation Mode"
    : "Hardware Mode"}
</p>
            </div>
          </div>

          <div className="mt-6 space-y-4">
  {[1, 2, 3].map((motor) => {
    const slot = deviceStatus?.slots?.[String(motor)];

    return (
      <div
        key={motor}
        className="flex items-center justify-between border-b border-white/20 pb-3"
      >
        <span className="text-sm text-pink-100">
          Motor {motor}
        </span>

        <span className="text-sm font-semibold">
          {loading
            ? "Checking..."
            : slot?.ready
              ? "Ready (Simulated)"
              : "Unavailable"}
        </span>
      </div>
    );
  })}
</div>

          <div className="mt-6 flex items-start gap-2 rounded-xl bg-white/10 p-3 text-xs leading-5 text-pink-50">
            <AlertCircle size={17} className="mt-0.5 shrink-0" />
            Device is running in simulation mode.
Physical motor operation is not verified.
          </div>
        </div>
      </section>
    </div>
  );
}

function StatCard({
  title,
  value,
  subtitle,
  icon: Icon,
}: {
  title: string;
  value: string;
  subtitle: string;
  icon: React.ElementType;
}) {
  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-5 shadow-sm">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-gray-500">{title}</p>
        <div className="rounded-xl bg-pink-50 p-2.5 text-[#d22b62]">
          <Icon size={20} />
        </div>
      </div>
      <h3 className="mt-4 text-2xl font-bold text-gray-900">{value}</h3>
      <p className="mt-1 text-xs text-gray-400">{subtitle}</p>
    </div>
  );
}
