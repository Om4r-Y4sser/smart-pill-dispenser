
import { apiRequest } from "./api.services";

export interface Schedule {
  id: string;
  medication_id: string;
  time: string;
  days: number[];
  start_date: string;
  end_date: string;
  enabled: boolean;
}

export interface ScheduleCreate {
  medication_id: string;
  time: string;
  days: number[];
  start_date: string;
  end_date: string;
  enabled: boolean;
}

export type ScheduleUpdate = Partial<ScheduleCreate>;

export const schedulesService = {
  getAll: () =>
    apiRequest<Schedule[]>("/api/schedules"),

  getById: (id: string) =>
    apiRequest<Schedule>(`/api/schedules/${id}`),

  create: (data: ScheduleCreate) =>
    apiRequest<Schedule>("/api/schedules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),

  update: (id: string, data: ScheduleUpdate) =>
    apiRequest<Schedule>(`/api/schedules/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),

  delete: (id: string) =>
    apiRequest<void>(`/api/schedules/${id}`, {
      method: "DELETE",
    }),

  toggle: (id: string, enabled?: boolean) =>
    apiRequest<Schedule>(
      `/api/schedules/${id}/toggle${
        enabled === undefined ? "" : `?enabled=${enabled}`
      }`,
      { method: "PATCH" }
    ),
};
