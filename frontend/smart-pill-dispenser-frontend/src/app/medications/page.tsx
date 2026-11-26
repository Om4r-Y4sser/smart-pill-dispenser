
"use client";

import { useEffect, useState } from "react";import {
  Plus,
  Pill,
  Pencil,
  Trash2,
  Search,
  X,
} from "lucide-react";
import {
  medicationService,
  type Medication,
} from "@/services/medication.services";

// type Medication = {
//   id: number;
//   name: string;
//   dosage: string;
//   slot: number;
//   description: string;
// };


export default function MedicationsPage() {
const [medications, setMedications] = useState<Medication[]>([]);
const [loading, setLoading] = useState(true);
const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  useEffect(() => {
  async function loadMedications() {
    try {
      setLoading(true);
      setError(null);

      const data = await medicationService.getAll();
      setMedications(data);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Failed to load medications"
      );
    } finally {
      setLoading(false);
    }
  }

  loadMedications();
}, []);
  const [form, setForm] = useState({
    name: "",
    dosage: "",
    slot: "1",
    description: "",
  });

  const filtered = medications.filter((med) =>
    med.name.toLowerCase().includes(search.toLowerCase())
  );

  function resetForm() {
    setForm({ name: "", dosage: "", slot: "1", description: "" });
    setEditingId(null);
    setShowForm(false);
  }
async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
  e.preventDefault();
  const slotAlreadyUsed = medications.some(
  (item) =>
    item.slot === Number(form.slot) &&
    item.id !== editingId
);

if (slotAlreadyUsed) {
  alert("This container is already assigned to another medication.");
  return;
}

  const medicationData = {
    name: form.name.trim(),
    description: form.description.trim(),
    slot: Number(form.slot),
    quantity_per_dose: Number(form.dosage),
    active: true,
  };

  try {
    if (editingId !== null) {
      await medicationService.update(editingId, medicationData);
    } else {
      await medicationService.create(medicationData);
    }

    const updatedMedications = await medicationService.getAll();
    setMedications(updatedMedications);

    resetForm();
  } catch (err) {
    alert(
      err instanceof Error ? err.message : "Failed to save medication"
    );
  }
}
  function handleEdit(medication: Medication) {
  setForm({
    name: medication.name,
    dosage: String(medication.quantity_per_dose),
    slot: String(medication.slot),
    description: medication.description,
  });

  setEditingId(medication.id);
  setShowForm(true);
}

  async function handleDelete(id: string) {
  if (
    !window.confirm("Are you sure you want to delete this medication?")
  ) {
    return;
  }

  try {
    await medicationService.delete(id);

    const updatedMedications = await medicationService.getAll();
    setMedications(updatedMedications);
  } catch (err) {
    alert(
      err instanceof Error ? err.message : "Failed to delete medication"
    );
  }
}

  return (
    <div className="space-y-8">
      <section className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
        <div>
          <p className="text-sm font-semibold text-[#d22b62]">Management</p>
          <h1 className="mt-1 text-3xl font-bold text-gray-900">Medications</h1>
          <p className="mt-2 text-sm text-gray-400">
            Manage your medicines and dispenser containers.
          </p>
        </div>

        <button
          onClick={() => setShowForm(true)}
          className="flex items-center justify-center gap-2 rounded-xl bg-[#d22b62] px-5 py-3 text-sm font-semibold text-white shadow-lg shadow-pink-100 transition hover:bg-[#bd2b5c]"
        >
          <Plus size={19} /> Add Medication
        </button>
      </section>

      <section className="grid grid-cols-1 gap-5 sm:grid-cols-3">
        <SummaryCard label="Total Medications" value={medications.length} />
        <SummaryCard label="Used Containers" value={new Set(medications.map((m) => m.slot)).size} />
        <SummaryCard label="Available Containers" value={3 - new Set(medications.map((m) => m.slot)).size} />
      </section>

      <section className="rounded-2xl border border-gray-100 bg-white p-5 shadow-sm">
        <div className="mb-6 flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
          <h2 className="text-lg font-bold text-gray-900">Your Medications</h2>

          <div className="flex items-center gap-2 rounded-xl bg-[#f6f5fb] px-4 py-3 sm:w-72">
            <Search size={18} className="text-gray-400" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search medications..."
              className="w-full bg-transparent text-sm outline-none"
            />
          </div>
        </div>

        {loading ? (
  <p className="py-12 text-center text-sm text-gray-400">
    Loading medications...
  </p>
) : error ? (
  <p className="py-12 text-center text-sm text-red-500">
    {error}
  </p>
) : filtered.length === 0 ? (
  <p className="py-12 text-center text-sm text-gray-400">
    No medications found.
  </p>
) : (
  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
    {filtered.map((medication) => (
      <div
        key={medication.id}
        className="rounded-xl border border-gray-100 p-5 transition hover:border-pink-200 hover:shadow-sm"
      >
        <div className="flex items-start justify-between">
          <div className="flex items-center gap-3">
            <div className="rounded-xl bg-pink-50 p-3 text-[#d22b62]">
              <Pill size={23} />
            </div>
            <div>
              <h3 className="font-bold text-gray-900">{medication.name}</h3>
              <p className="mt-1 text-sm text-gray-400">
                {medication.quantity_per_dose}{" "}
                {medication.quantity_per_dose === 1 ? "Pill" : "Pills"}
              </p>
            </div>
          </div>

          <span
  className={`rounded-full px-3 py-1 text-xs font-semibold ${
    medication.active
      ? "bg-green-50 text-green-600"
      : "bg-gray-100 text-gray-500"
  }`}
>
  {medication.active ? "Active" : "Paused"}
</span>
        </div>

        <p className="mt-5 text-sm text-gray-500">
          {medication.description || "No description"}
        </p>

        <div className="mt-5 flex items-center justify-between border-t border-gray-100 pt-4">
          <span className="rounded-lg bg-[#f6f5fb] px-3 py-2 text-xs font-semibold text-gray-600">
            Container {medication.slot}
          </span>

          <div className="flex gap-2">
            <button
              onClick={() => handleEdit(medication)}
              className="rounded-lg p-2 text-gray-400 transition hover:bg-blue-50 hover:text-blue-600"
              aria-label={`Edit ${medication.name}`}
            >
              <Pencil size={17} />
            </button>
            <button
              onClick={() => handleDelete(medication.id)}
              className="rounded-lg p-2 text-gray-400 transition hover:bg-red-50 hover:text-red-500"
              aria-label={`Delete ${medication.name}`}
            >
              <Trash2 size={17} />
            </button>
          </div>
        </div>
      </div>
    ))}
  </div>
)}

        {filtered.length === 0 && (
          <div className="py-12 text-center text-sm text-gray-400">
            No medications found.
          </div>
        )}
      </section>

      {showForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form
            onSubmit={handleSubmit}
            className="w-full max-w-lg space-y-5 rounded-2xl bg-white p-6 shadow-xl"
          >
            <div className="flex items-center justify-between">
              <h2 className="text-xl font-bold text-gray-900">
                {editingId !== null ? "Edit Medication" : "Add Medication"}
              </h2>
              <button type="button" onClick={resetForm} aria-label="Close">
                <X className="text-gray-400" />
              </button>
            </div>

            <div>
              <label className="mb-2 block text-sm font-semibold text-gray-600">Medicine Name</label>
              <input
                required
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="Enter medicine name"
                className="w-full rounded-xl border border-gray-200 px-4 py-3 text-sm outline-none focus:border-[#d22b62]"
              />
            </div>

            <div>
              <label className="mb-2 block text-sm font-semibold text-gray-600">Dosage</label>
              <input
  required
  type="number"
  min="1"
  step="1"
  value={form.dosage}
  onChange={(e) => setForm({ ...form, dosage: e.target.value })}
  placeholder="Enter number of pills"
  className="w-full rounded-xl border border-gray-200 px-4 py-3 text-sm outline-none focus:border-[#d22b62]"
/>
            </div>

            <div>
              <label className="mb-2 block text-sm font-semibold text-gray-600">Dispenser Container</label>
              <select
                value={form.slot}
                onChange={(e) => setForm({ ...form, slot: e.target.value })}
                className="w-full rounded-xl border border-gray-200 px-4 py-3 text-sm outline-none focus:border-[#d22b62]"
              >
                {[1, 2, 3].map((slot) => (
                  <option key={slot} value={slot}>Container {slot}</option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-2 block text-sm font-semibold text-gray-600">Description</label>
              <input
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                placeholder="Optional description"
                className="w-full rounded-xl border border-gray-200 px-4 py-3 text-sm outline-none focus:border-[#d22b62]"
              />
            </div>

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
                className="flex-1 rounded-xl bg-[#d22b62] py-3 text-sm font-semibold text-white hover:bg-[#bd2b5c]"
              >
                Save Medication
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

function SummaryCard({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-2xl border border-gray-100 bg-white p-5 shadow-sm">
      <p className="text-sm text-gray-500">{label}</p>
      <p className="mt-3 text-3xl font-bold text-gray-900">{value}</p>
    </div>
  );
}
