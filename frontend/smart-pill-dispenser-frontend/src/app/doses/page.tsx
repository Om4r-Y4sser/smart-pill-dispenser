
"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  CheckCircle2,
  Clock,
  Search,
  XCircle,
  Pill,
  CalendarDays,
  Filter,
  AlertCircle,
} from "lucide-react";

import { dosesService } from "@/services/doses.services";
import { medicationService } from "@/services/medication.services";

import type { Dose } from "@/services/doses.services";
import type { Medication } from "@/services/medication.services";

type DoseStatus =
  | "taken"
  | "missed"
  | "pending"
  | "dispensed"
  | "dispensing"
  | "failed"
  | "unknown";

type StatusFilter = "All" | DoseStatus;

export default function DosesPage() {
  const [doses, setDoses] = useState<Dose[]>([]);
  const [medications, setMedications] = useState<Medication[]>([]);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] =
    useState<StatusFilter>("All");

  // Load doses and medications from backend
  useEffect(() => {
    async function loadDoseHistory() {
      try {
        setLoading(true);
        setError(null);

        const [dosesData, medicationsData] = await Promise.all([
          dosesService.getAll(),
          medicationService.getAll(),
        ]);

        setDoses(dosesData);
        setMedications(medicationsData);
      } catch (err) {
        setError(
          err instanceof Error
            ? err.message
            : "Failed to load dose history"
        );
      } finally {
        setLoading(false);
      }
    }

    loadDoseHistory();
  }, []);

  // Normalize backend status
  function normalizeStatus(status: string): DoseStatus {
    const normalized = status.toLowerCase();

    const validStatuses: DoseStatus[] = [
      "taken",
      "missed",
      "pending",
      "dispensed",
      "dispensing",
      "failed",
    ];

    return validStatuses.includes(normalized as DoseStatus)
      ? (normalized as DoseStatus)
      : "unknown";
  }

  // Format date
  function formatDate(value: string) {
    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
      return value;
    }

    return date.toLocaleDateString("en-US", {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }

  // Format time
  function formatTime(value: string) {
    const date = new Date(value);

    if (Number.isNaN(date.getTime())) {
      return value;
    }

    return date.toLocaleTimeString("en-US", {
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  // Get status style
  function getStatusStyle(status: DoseStatus) {
    switch (status) {
      case "taken":
        return "bg-emerald-50 text-emerald-700";

      case "missed":
        return "bg-red-50 text-red-600";

      case "pending":
        return "bg-amber-50 text-amber-700";

      case "dispensed":
        return "bg-blue-50 text-blue-700";

      case "dispensing":
        return "bg-purple-50 text-purple-700";

      case "failed":
        return "bg-red-100 text-red-700";

      default:
        return "bg-gray-100 text-gray-600";
    }
  }

  function getStatusLabel(status: DoseStatus) {
    if (status === "unknown") return "Unknown";

    return status.charAt(0).toUpperCase() + status.slice(1);
  }

  // Find medication information for each dose
  const medicationMap = useMemo(() => {
    return new Map(
      medications.map((medication) => [
        medication.id,
        medication,
      ])
    );
  }, [medications]);

  // Search and status filtering
  const filteredDoses = useMemo(() => {
    return doses.filter((dose) => {
      const medication = medicationMap.get(dose.medication_id);

      const medicationName =
        dose.medication_name || medication?.name || "Unknown Medication";

      const matchesSearch = medicationName
        .toLowerCase()
        .includes(search.toLowerCase());

      const matchesStatus =
        statusFilter === "All" ||
        normalizeStatus(dose.status) === statusFilter;

      return matchesSearch && matchesStatus;
    });
  }, [doses, medications, search, statusFilter]);

  // Statistics
  const total = doses.length;

  const taken = doses.filter(
    (dose) => normalizeStatus(dose.status) === "taken"
  ).length;

  const missed = doses.filter(
    (dose) => normalizeStatus(dose.status) === "missed"
  ).length;

  const pending = doses.filter(
    (dose) => normalizeStatus(dose.status) === "pending"
  ).length;

  const stats = [
    {
      title: "Total Doses",
      value: total,
      icon: Activity,
      color: "text-[#d22b62]",
      bg: "bg-[#fce8ef]",
    },
    {
      title: "Taken",
      value: taken,
      icon: CheckCircle2,
      color: "text-emerald-600",
      bg: "bg-emerald-50",
    },
    {
      title: "Missed",
      value: missed,
      icon: XCircle,
      color: "text-red-500",
      bg: "bg-red-50",
    },
    {
      title: "Pending",
      value: pending,
      icon: Clock,
      color: "text-amber-600",
      bg: "bg-amber-50",
    },
  ];

  return (
    <div className="space-y-8">
      {/* Page Heading */}
      <div>
        <div className="flex items-center gap-2 text-sm text-[#d22b62] font-semibold mb-2">
          <Activity size={17} />
          <span>Medication Tracking</span>
        </div>

        <h1 className="text-3xl font-bold text-gray-800">
          Dose History
        </h1>

        <p className="text-gray-500 mt-2">
          Track your medication intake and keep up with your health routine.
        </p>
      </div>

      {/* Error Message */}
      {error && (
        <div className="flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-600">
          <AlertCircle size={20} className="shrink-0" />
          <div>
            <p className="font-semibold">
              Failed to load dose history
            </p>
            <p className="mt-1">{error}</p>
          </div>
        </div>
      )}

      {/* Statistics */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-5">
        {stats.map((stat) => {
          const Icon = stat.icon;

          return (
            <div
              key={stat.title}
              className="bg-white rounded-2xl p-5 border border-[#eeeef3] shadow-sm"
            >
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm text-gray-500">
                    {stat.title}
                  </p>

                  <h2 className="text-3xl font-bold text-gray-800 mt-2">
                    {loading ? "..." : stat.value}
                  </h2>
                </div>

                <div className={`p-3 rounded-xl ${stat.bg}`}>
                  <Icon size={23} className={stat.color} />
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* History Section */}
      <div className="bg-white rounded-2xl border border-[#eeeef3] shadow-sm overflow-hidden">
        <div className="p-6 border-b border-gray-100">
          <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-5">
            <div>
              <h2 className="text-xl font-bold text-gray-800">
                Medication Records
              </h2>

              <p className="text-sm text-gray-500 mt-1">
                A detailed record of your medication doses.
              </p>
            </div>

            <div className="flex flex-col sm:flex-row gap-3">
              {/* Search */}
              <div className="relative">
                <Search
                  size={18}
                  className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400"
                />

                <input
                  type="text"
                  placeholder="Search medication..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  className="w-full sm:w-56 pl-10 pr-4 py-2.5 rounded-xl border border-gray-200 outline-none focus:border-[#d22b62] text-sm"
                />
              </div>

              {/* Status Filter */}
              <div className="relative">
                <Filter
                  size={17}
                  className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400 pointer-events-none"
                />

                <select
                  value={statusFilter}
                  onChange={(e) =>
                    setStatusFilter(e.target.value as StatusFilter)
                  }
                  className="w-full sm:w-44 pl-10 pr-4 py-2.5 rounded-xl border border-gray-200 outline-none focus:border-[#d22b62] bg-white text-sm appearance-none"
                >
                  <option value="All">All Status</option>
                  <option value="taken">Taken</option>
                  <option value="missed">Missed</option>
                  <option value="pending">Pending</option>
                  <option value="dispensing">Dispensing</option>
                  <option value="dispensed">Dispensed</option>
                  <option value="failed">Failed</option>
                </select>
              </div>
            </div>
          </div>
        </div>

        {/* Records */}
        <div className="overflow-x-auto">
          <table className="w-full text-left">
            <thead>
              <tr className="bg-[#faf9fc] text-gray-500 text-xs uppercase tracking-wider">
                <th className="px-6 py-4 font-semibold">
                  Medication
                </th>

                <th className="px-6 py-4 font-semibold">
                  Container
                </th>

                <th className="px-6 py-4 font-semibold">
                  Date & Time
                </th>

                <th className="px-6 py-4 font-semibold">
                  Dosage
                </th>

                <th className="px-6 py-4 font-semibold">
                  Status
                </th>
              </tr>
            </thead>

            <tbody className="divide-y divide-gray-100">
              {!loading &&
                !error &&
                filteredDoses.map((dose) => {
                  const medication = medicationMap.get(
                    dose.medication_id
                  );

                  const status = normalizeStatus(dose.status);

                  // Prefer details returned with the dose (they survive medication archival)
                  const medicationName =
                    dose.medication_name || medication?.name;
                  const slot = dose.medication_slot ?? medication?.slot;
                  const quantity =
                    dose.medication_quantity_per_dose ??
                    medication?.quantity_per_dose;

                  return (
                    <tr
                      key={dose.id}
                      className="hover:bg-[#fdf9fb] transition-colors"
                    >
                      <td className="px-6 py-4">
                        <div className="flex items-center gap-3">
                          <div className="w-10 h-10 rounded-xl bg-[#fce8ef] flex items-center justify-center">
                            <Pill
                              size={19}
                              className="text-[#d22b62]"
                            />
                          </div>

                          <span className="font-semibold text-gray-800 whitespace-nowrap">
                            {medicationName || "Unknown Medication"}
                          </span>
                        </div>
                      </td>

                      <td className="px-6 py-4 text-sm text-gray-600">
                        {slot !== undefined && slot !== null
                          ? `Container ${slot}`
                          : "Unknown"}
                      </td>

                      <td className="px-6 py-4">
                        <div className="flex items-center gap-2 text-sm text-gray-600 whitespace-nowrap">
                          <CalendarDays
                            size={15}
                            className="text-gray-400"
                          />
                          {formatDate(dose.scheduled_at)}
                        </div>

                        <p className="text-xs text-gray-400 mt-1 ml-5">
                          {formatTime(dose.scheduled_at)}
                        </p>
                      </td>

                      <td className="px-6 py-4 text-sm text-gray-600">
                        {quantity !== undefined && quantity !== null
                          ? `${quantity} ${
                              quantity === 1 ? "Pill" : "Pills"
                            }`
                          : "—"}
                      </td>

                      <td className="px-6 py-4">
                        <span
                          className={`inline-flex items-center px-3 py-1.5 rounded-full text-xs font-semibold ${getStatusStyle(
                            status
                          )}`}
                        >
                          {getStatusLabel(status)}
                        </span>
                      </td>
                    </tr>
                  );
                })}
            </tbody>
          </table>

          {/* Loading State */}
          {loading && (
            <div className="py-16 text-center text-sm text-gray-400">
              Loading dose history...
            </div>
          )}

          {/* Empty State */}
          {!loading && !error && filteredDoses.length === 0 && (
            <div className="py-16 text-center">
              <div className="w-14 h-14 mx-auto rounded-full bg-gray-100 flex items-center justify-center mb-3">
                <Search size={23} className="text-gray-400" />
              </div>

              <h3 className="font-semibold text-gray-700">
                No doses found
              </h3>

              <p className="text-sm text-gray-400 mt-1">
                Try changing your search or filter.
              </p>
            </div>
          )}
        </div>

        <div className="px-6 py-4 border-t border-gray-100 text-sm text-gray-400">
          Showing {loading ? "..." : filteredDoses.length} of{" "}
          {loading ? "..." : total} dose records
        </div>
      </div>

      <p className="text-xs text-gray-400 text-center">
        Dose history is loaded from your backend.
      </p>
    </div>
  );
}
