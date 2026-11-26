
import { apiRequest } from "./api.services";

export interface Medication {
  id: string;
  name: string;
  description: string;
  slot: number;
  quantity_per_dose: number;
  active: boolean;
  created_at: string;
}

export interface MedicationCreate {
  name: string;
  description: string;
  slot: number;
  quantity_per_dose: number;
  active: boolean;
}

export type MedicationUpdate = Partial<MedicationCreate>;

export const medicationService = {
  getAll: () =>
    apiRequest<Medication[]>("/api/medications"),

  getById: (id: string) =>
    apiRequest<Medication>(`/api/medications/${id}`),

  create: (data: MedicationCreate) =>
    apiRequest<Medication>("/api/medications", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),

  update: (id: string, data: MedicationUpdate) =>
    apiRequest<Medication>(`/api/medications/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),

  delete: (id: string) =>
    apiRequest<void>(`/api/medications/${id}`, {
      method: "DELETE",
    }),
};
