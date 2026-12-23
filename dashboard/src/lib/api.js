
const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/$/, "");

async function request(path, token, options = {}) {
  let response;

  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        ...options.headers,
      },
    });
  } catch {
    throw new Error("Cannot reach the CRM server. Check that the backend is running.");
  }

  const data = await response.json().catch(() => ({}));

  if (!response.ok) {
    throw new Error(data.detail || `Request failed: ${response.status}`);
  }

  return data;
}

export const api = {
  me: (token) => request("/api/v1/admin/me", token),

  dashboard: (token) => request("/api/v1/admin/dashboard", token),

  leads: (token, params = {}) => {
    const query = new URLSearchParams();

    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== "") {
        query.set(key, value);
      }
    });

    return request(`/api/v1/admin/leads?${query.toString()}`, token);
  },

  lead: (token, id) =>
    request(`/api/v1/admin/leads/${id}`, token),

  updateLead: (token, id, payload) =>
    request(`/api/v1/admin/leads/${id}`, token, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  setCallDone: (token, id, done) =>
    request(`/api/v1/admin/leads/${id}/call`, token, {
      method: "PATCH",
      body: JSON.stringify({ done }),
    }),

  createFollowup: (token, leadId, payload) =>
    request(`/api/v1/admin/leads/${leadId}/followups`, token, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  followups: (token, status) => {
    const query = status
      ? `?status=${encodeURIComponent(status)}`
      : "";

    return request(`/api/v1/admin/followups${query}`, token);
  },

  updateFollowup: (token, id, payload) =>
    request(`/api/v1/admin/followups/${id}`, token, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  notifications: (token) =>
    request("/api/v1/admin/notifications", token),

  // One login / logout email per sign-in session (server-side).
  recordLogin: (token) =>
    request("/api/v1/admin/session/login", token, { method: "POST" }),
  recordLogout: (token) =>
    request("/api/v1/admin/session/logout", token, { method: "POST" }),

  // The dashboard was opened: resets the unviewed-lead counter and
  // returns how many new leads were waiting.
  markNotificationsSeen: (token) =>
    request("/api/v1/admin/notifications/seen", token, { method: "POST" }),
};
