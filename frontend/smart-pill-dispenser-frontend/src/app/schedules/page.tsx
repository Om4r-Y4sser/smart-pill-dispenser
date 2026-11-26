
"use client";

import { useEffect, useState } from "react";
import {
  Plus,
  Clock,
  CalendarDays,
  Pill,
  Pencil,
  Trash2,
  Search,
  X,
  Repeat,
  CheckCircle2,
  PauseCircle,
} from "lucide-react";

import {
  schedulesService,
  type Schedule as ApiSchedule,
} from "@/services/schedules.services";

import {
  medicationService,
  type Medication,
} from "@/services/medication.services";

type Schedule = {
  id: number;
  medication: string;
  time: string;
  dose: string;
  slot: number;
  days: string[];
  enabled: boolean;
};

const weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const initialSchedules: Schedule[] = [
  {
    id: 1,
    medication: "Vitamin D",
    time: "08:00",
    dose: "1 pill",
    slot: 1,
    days: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    enabled: true,
  },
  {
    id: 2,
    medication: "Omega 3",
    time: "14:00",
    dose: "1 pill",
    slot: 2,
    days: ["Mon", "Wed", "Fri"],
    enabled: true,
  },
  {
    id: 3,
    medication: "Magnesium",
    time: "21:00",
    dose: "1 pill",
    slot: 3,
    days: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    enabled: false,
  },
];

const emptyForm = {
  medication: "",
  time: "08:00",
  dose: "1",
  slot: "1",
  days: [...weekdays],
  startDate: "2026-11-25",
  endDate: "2026-12-25",
};
export default function SchedulesPage() {
  const [schedules, setSchedules] = useState<ApiSchedule[]>([]);
const [medications, setMedications] = useState<Medication[]>([]);
const [loading, setLoading] = useState(true);
const [error, setError] = useState<string | null>(null);

const [search, setSearch] = useState("");
const [showForm, setShowForm] = useState(false);
const [editingId, setEditingId] = useState<string | null>(null);

const [form, setForm] = useState({
  medication: "",
  time: "08:00",
  dose: "1",
  slot: "1",
  days: [...weekdays],
  startDate: "2026-11-25",
  endDate: "2026-12-25",
});
useEffect(() => {
  async function loadData() {
    try {
      setLoading(true);
      setError(null);

      const [scheduleData, medicationData] = await Promise.all([
        schedulesService.getAll(),
        medicationService.getAll(),
      ]);

      setSchedules(scheduleData);
      setMedications(medicationData);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Failed to load schedules"
      );
    } finally {
      setLoading(false);
    }
  }

  loadData();
}, []);

  const displaySchedules = schedules.map((schedule) => {
  const medication = medications.find(
    (item) => item.id === schedule.medication_id
  );

  return {
    ...schedule,
    medication: medication?.name ?? "Unknown Medication",
    dose: `${medication?.quantity_per_dose ?? 1} ${
      medication?.quantity_per_dose === 1 ? "pill" : "pills"
    }`,
    slot: medication?.slot ?? 0,
    displayDays: schedule.days.map(
      (day) => weekdays[day] ?? `Day ${day}`
    ),
  };
});

const activeCount = schedules.filter(
  (item) => item.enabled
).length;

const filteredSchedules = displaySchedules.filter((item) =>
  item.medication.toLowerCase().includes(search.toLowerCase())
);
const selectedMedication = medications.find(
  (item) => item.id === form.medication
);
  function resetForm() {
    setForm({ ...emptyForm, days: [...weekdays] });
    setEditingId(null);
    setShowForm(false);
  }

  function toggleDay(day: string) {
    setForm((current) => ({
      ...current,
      days: current.days.includes(day)
        ? current.days.filter((item) => item !== day)
        : [...current.days, day],
    }));
  }

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
  e.preventDefault();

  if (form.days.length === 0) {
    alert("Please select at least one day.");
    return;
  }

  if (!form.medication) {
    alert("Please select a medication.");
    return;
  }

  const existingSchedule = schedules.find(
    (item) => item.id === editingId
  );

  if (form.endDate < form.startDate) {
  alert("End date cannot be before start date.");
  return;
}

  if (!selectedMedication) {
  alert("Selected medication was not found.");
  return;
}
  const scheduleData = {
    medication_id: form.medication,
    time: form.time,
    days: weekdays
      .map((day, index) => (form.days.includes(day) ? index : -1))
      .filter((day) => day !== -1),
    start_date: form.startDate,
    end_date: form.endDate,
    enabled: existingSchedule?.enabled ?? true,
  };

  try {
    if (editingId) {
      await schedulesService.update(editingId, scheduleData);
    } else {
      await schedulesService.create(scheduleData);
    }

    const updatedSchedules = await schedulesService.getAll();
    setSchedules(updatedSchedules);

    resetForm();
  } catch (err) {
    alert(
      err instanceof Error ? err.message : "Failed to save schedule"
    );
  }
}

  function handleEdit(schedule: ApiSchedule) {
  const medication = medications.find(
    (item) => item.id === schedule.medication_id
  );

  setForm({
    medication: schedule.medication_id,
    time: schedule.time,
    dose: String(medication?.quantity_per_dose ?? 1),
    slot: String(medication?.slot ?? 1),
    days: schedule.days.map((day) => weekdays[day]),
    startDate: schedule.start_date,
    endDate: schedule.end_date,
  });

  setEditingId(schedule.id);
  setShowForm(true);
}

  async function handleDelete(id: string) {
  if (!window.confirm("Are you sure you want to delete this schedule?")) {
    return;
  }

  try {
    await schedulesService.delete(id);

    const updatedSchedules = await schedulesService.getAll();
    setSchedules(updatedSchedules);
  } catch (err) {
    alert(
      err instanceof Error ? err.message : "Failed to delete schedule"
    );
  }
}

  async function toggleSchedule(id: string) {
  const schedule = schedules.find((item) => item.id === id);

  if (!schedule) return;

  try {
    const updatedSchedule = await schedulesService.toggle(
      id,
      !schedule.enabled
    );

    setSchedules((current) =>
      current.map((item) =>
        item.id === id ? updatedSchedule : item
      )
    );
  } catch (err) {
    alert(
      err instanceof Error ? err.message : "Failed to update schedule"
    );
  }
}

  function formatTime(time: string) {
    const [hours, minutes] = time.split(":").map(Number);
    const period = hours >= 12 ? "PM" : "AM";
    const hour = hours % 12 || 12;

    return `${hour}:${String(minutes).padStart(2, "0")} ${period}`;
  }

  return (
    <div className="space-y-8">
      {/* Page Header */}
      <section className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
        <div>
          <p className="text-sm font-semibold text-[#d22b62]">
            Medication Planning
          </p>
          <h1 className="mt-1 text-3xl font-bold text-gray-900">
            Schedules
          </h1>
          <p className="mt-2 text-sm text-gray-400">
            Organize your medication times and recurring doses.
          </p>
        </div>

        <button
          onClick={() => setShowForm(true)}
          className="flex items-center justify-center gap-2 rounded-xl bg-[#d22b62] px-5 py-3 text-sm font-semibold text-white shadow-lg shadow-pink-100 transition hover:bg-[#bd2b5c]"
        >
          <Plus size={19} />
          Add Schedule
        </button>
      </section>

      {/* Summary Cards */}
      <section className="grid grid-cols-1 gap-5 sm:grid-cols-3">
        <SummaryCard
          title="Total Schedules"
          value={schedules.length}
          icon={CalendarDays}
        />
        <SummaryCard
          title="Active Schedules"
          value={activeCount}
          icon={CheckCircle2}
        />
        <SummaryCard
          title="Paused Schedules"
          value={schedules.length - activeCount}
          icon={PauseCircle}
        />
      </section>

      {/* Schedule List */}
      <section className="rounded-2xl border border-gray-100 bg-white p-5 shadow-sm">
        <div className="mb-6 flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
          <div>
            <h2 className="text-lg font-bold text-gray-900">
              Your Schedules
            </h2>
            <p className="mt-1 text-sm text-gray-400">
              Manage your recurring medication reminders.
            </p>
          </div>

          <div className="flex items-center gap-2 rounded-xl bg-[#f6f5fb] px-4 py-3 sm:w-72">
            <Search size={18} className="text-gray-400" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search schedules..."
              className="w-full bg-transparent text-sm outline-none"
            />
          </div>
        </div>

        <div className="space-y-4">
          {filteredSchedules.map((schedule) => (
            <div
              key={schedule.id}
              className="rounded-xl border border-gray-100 p-5 transition hover:border-pink-200 hover:shadow-sm"
            >
              <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-start">
                <div className="flex items-start gap-4">
                  <div className="rounded-xl bg-pink-50 p-3 text-[#d22b62]">
                    <Pill size={24} />
                  </div>

                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="font-bold text-gray-900">
                        {schedule.medication}
                      </h3>

                      <span
                        className={`rounded-full px-3 py-1 text-xs font-semibold ${
                          schedule.enabled
                            ? "bg-green-50 text-green-600"
                            : "bg-gray-100 text-gray-500"
                        }`}
                      >
                        {schedule.enabled ? "Active" : "Paused"}
                      </span>
                    </div>

                    <p className="mt-2 text-sm text-gray-400">
                      {schedule.dose} · Container {schedule.slot}
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <button
                    onClick={() => toggleSchedule(schedule.id)}
                    title={schedule.enabled ? "Pause schedule" : "Enable schedule"}
                    className={`rounded-lg p-2 transition ${
                      schedule.enabled
                        ? "text-green-600 hover:bg-green-50"
                        : "text-gray-400 hover:bg-gray-100"
                    }`}
                  >
                    {schedule.enabled ? (
                      <CheckCircle2 size={19} />
                    ) : (
                      <PauseCircle size={19} />
                    )}
                  </button>

                  <button
                    onClick={() => handleEdit(schedule)}
                    aria-label={`Edit ${schedule.medication} schedule`}
                    className="rounded-lg p-2 text-gray-400 transition hover:bg-blue-50 hover:text-blue-600"
                  >
                    <Pencil size={18} />
                  </button>

                  <button
                    onClick={() => handleDelete(schedule.id)}
                    aria-label={`Delete ${schedule.medication} schedule`}
                    className="rounded-lg p-2 text-gray-400 transition hover:bg-red-50 hover:text-red-500"
                  >
                    <Trash2 size={18} />
                  </button>
                </div>
              </div>

              <div className="mt-5 flex flex-col gap-4 border-t border-gray-100 pt-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-center gap-2 text-sm font-semibold text-gray-700">
                  <Clock size={17} className="text-[#d22b62]" />
                  {formatTime(schedule.time)}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {schedule.displayDays.map((day) => (
                    <span
                      key={day}
                      className="rounded-lg bg-pink-50 px-3 py-1.5 text-xs font-semibold text-[#d22b62]"
                    >
                      {day}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          ))}

          {filteredSchedules.length === 0 && (
            <div className="py-12 text-center text-sm text-gray-400">
              No schedules found.
            </div>
          )}
        </div>
      </section>

      {/* Add / Edit Modal */}
      {showForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-black/40 p-4">
          <form
            onSubmit={handleSubmit}
            className="my-auto w-full max-w-lg space-y-5 rounded-2xl bg-white p-6 shadow-xl"
          >
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-xl font-bold text-gray-900">
                  {editingId !== null ? "Edit Schedule" : "Add Schedule"}
                </h2>
                <p className="mt-1 text-xs text-gray-400">
                  Set your medication reminder details.
                </p>
              </div>

              <button
                type="button"
                onClick={resetForm}
                aria-label="Close form"
                className="rounded-lg p-2 text-gray-400 hover:bg-gray-100"
              >
                <X size={20} />
              </button>
            </div>

            {/* Medication */}
<div>
  <label className="mb-2 block text-sm font-semibold text-gray-600">
    Medication Name
  </label>

  <select
    required
    value={form.medication}
    onChange={(e) =>
      setForm({ ...form, medication: e.target.value })
    }
    className="w-full rounded-xl border border-gray-200 px-4 py-3 text-sm outline-none focus:border-[#d22b62]"
  >
    <option value="">Select medication</option>

    {medications.map((medication) => (
      <option key={medication.id} value={medication.id}>
        {medication.name} - Container {medication.slot}
      </option>
    ))}
  </select>
</div>

            {/* Time and Dose */}
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="mb-2 block text-sm font-semibold text-gray-600">
                  Dose Time
                </label>
                <input
                  required
                  type="time"
                  value={form.time}
                  onChange={(e) =>
                    setForm({ ...form, time: e.target.value })
                  }
                  className="w-full rounded-xl border border-gray-200 px-3 py-3 text-sm outline-none focus:border-[#d22b62]"
                />
              </div>

              <div>
  <label className="mb-2 block text-sm font-semibold text-gray-600">
    Number of Pills
  </label>

  <div className="w-full rounded-xl border border-gray-200 bg-gray-50 px-3 py-3 text-sm text-gray-700">
    {selectedMedication
      ? `${selectedMedication.quantity_per_dose} ${
          selectedMedication.quantity_per_dose === 1 ? "Pill" : "Pills"
        }`
      : "Select a medication first"}
  </div>
</div>
            </div>

            {/* Container */}
<div>
  <label className="mb-2 block text-sm font-semibold text-gray-600">
    Dispenser Container
  </label>

  <div className="w-full rounded-xl border border-gray-200 bg-gray-50 px-4 py-3 text-sm text-gray-700">
    {selectedMedication
      ? `Container ${selectedMedication.slot}`
      : "Select a medication first"}
  </div>
</div>
            {/* Schedule Date Range */}
<div className="grid grid-cols-2 gap-4">
  <div>
    <label className="mb-2 block text-sm font-semibold text-gray-600">
      Start Date
    </label>
    <input
      required
      type="date"
      value={form.startDate}
      onChange={(e) =>
        setForm({ ...form, startDate: e.target.value })
      }
      className="w-full rounded-xl border border-gray-200 px-3 py-3 text-sm outline-none focus:border-[#d22b62]"
    />
  </div>

  <div>
    <label className="mb-2 block text-sm font-semibold text-gray-600">
      End Date
    </label>
    <input
      required
      type="date"
      min={form.startDate}
      value={form.endDate}
      onChange={(e) =>
        setForm({ ...form, endDate: e.target.value })
      }
      className="w-full rounded-xl border border-gray-200 px-3 py-3 text-sm outline-none focus:border-[#d22b62]"
    />
  </div>
</div>

            {/* Repeat Days */}
            <div>
              <div className="mb-3 flex items-center gap-2">
                <Repeat size={17} className="text-[#d22b62]" />
                <label className="text-sm font-semibold text-gray-600">
                  Repeat Days
                </label>
              </div>

              <div className="grid grid-cols-4 gap-2 sm:grid-cols-7">
                {weekdays.map((day) => {
                  const selected = form.days.includes(day);

                  return (
                    <button
                      key={day}
                      type="button"
                      onClick={() => toggleDay(day)}
                      className={`rounded-lg py-3 text-xs font-semibold transition ${
                        selected
                          ? "bg-[#d22b62] text-white"
                          : "bg-[#f6f5fb] text-gray-500 hover:bg-pink-50"
                      }`}
                    >
                      {day}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Actions */}
            <div className="flex gap-3 pt-2">
              <button
                type="button"
                onClick={resetForm}
                className="flex-1 rounded-xl border border-gray-200 py-3 text-sm font-semibold text-gray-600 hover:bg-gray-50"
              >
                Cancel
              </button>

              <button
                type="submit"
                className="flex-1 rounded-xl bg-[#d22b62] py-3 text-sm font-semibold text-white transition hover:bg-[#bd2b5c]"
              >
                {editingId !== null ? "Save Changes" : "Create Schedule"}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

function SummaryCard({
  title,
  value,
  icon: Icon,
}: {
  title: string;
  value: number;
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

      <p className="mt-4 text-3xl font-bold text-gray-900">{value}</p>
    </div>
  );
}
