// Shared display helpers, so every page shows the same values the same way.

export function customerName(customer) {
  customer = customer || {};
  return (
    customer.name ||
    customer.whatsapp_profile_name ||
    customer.phone_e164 ||
    "Customer"
  );
}

export function initials(customer) {
  customer = customer || {};
  const name = customer.name || customer.whatsapp_profile_name;

  if (!name) return "#";

  return name
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0].toUpperCase())
    .join("");
}

export function hasName(customer) {
  customer = customer || {};
  return Boolean(customer.name || customer.whatsapp_profile_name);
}

// Stable colour index for an id, so an avatar keeps its colour.
export function toneIndex(id = "") {
  let hash = 0;
  for (const char of id) hash = (hash * 31 + char.charCodeAt(0)) % 997;
  return hash % 5;
}

export function money(value) {
  if (value == null || value === "") return null;
  return `₹${Number(value).toLocaleString("en-IN")}`;
}

export function productName(lead) {
  lead = lead || {};
  return lead.product_model || lead.interested_product || null;
}

// Same levels as the backend lead scoring (app/qualification/scoring.py).
export function scoreLevel(score) {
  const value = Number(score || 0);

  if (value >= 80) return { label: "High", tone: "high" };
  if (value >= 60) return { label: "Hot", tone: "hot" };
  if (value >= 30) return { label: "Warm", tone: "warm" };
  return { label: "Cold", tone: "cold" };
}

export function lastActivity(lead) {
  lead = lead || {};
  return lead.last_message_at || lead.created_at || null;
}

export function dateTime(value) {
  if (!value) return "—";

  return new Date(value).toLocaleString("en-IN", {
    day: "2-digit",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

function startOfDay(date) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate());
}

// "Today", "Yesterday" or "Older", by calendar day in the browser's timezone.
export function dayGroup(value) {
  if (!value) return "Older";

  const today = startOfDay(new Date());
  const day = startOfDay(new Date(value));
  const days = Math.round((today - day) / 86400000);

  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return "Older";
}

export function timeAgo(value) {
  if (!value) return "—";

  const date = new Date(value);
  const group = dayGroup(value);

  if (group === "Today") {
    const seconds = Math.round((Date.now() - date.getTime()) / 1000);

    if (seconds < 60) return "Just now";
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
    return `${Math.floor(seconds / 3600)} h ago`;
  }

  const time = date.toLocaleTimeString("en-IN", {
    hour: "numeric",
    minute: "2-digit",
  });

  if (group === "Yesterday") return `Yesterday, ${time}`;

  return dateTime(value);
}

export function capitalize(value = "") {
  return value ? value[0].toUpperCase() + value.slice(1) : "";
}
