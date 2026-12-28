// Open backend endpoints: calls go through /api/* (Next rewrite → backend).

import { rawReq } from "./http";
import type { HealthResponse, WorkflowOption } from "./types";

const BASE = "/api";

export const api = {
  health: () => rawReq<HealthResponse>(`${BASE}/health`),
  workflows: () => rawReq<WorkflowOption[]>(`${BASE}/v1/workflows`),
};
