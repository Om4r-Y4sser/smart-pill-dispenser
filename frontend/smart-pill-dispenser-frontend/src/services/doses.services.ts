
import { apiRequest } from "./api.services";

export interface Dose {
  id: string;
  schedule_id: string;
  medication_id: string;
  scheduled_at: string;
  dispensed_at: string | null;
  taken_at: string | null;
  status: string;
  message: string | null;
  medication_name?: string | null;
  medication_slot?: number | null;
  medication_quantity_per_dose?: number | null;
}

export const dosesService = {
  getAll: (date?: string) =>
    apiRequest<Dose[]>(
      `/api/doses${date ? `?date=${date}` : ""}`
    ),
};
