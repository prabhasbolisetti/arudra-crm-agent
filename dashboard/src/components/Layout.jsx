import { useCallback, useEffect, useRef, useState } from "react";
import { Bell, Menu, MessageCircle } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import Sidebar from "./Sidebar";
import { api } from "../lib/api";
import { useApi } from "../lib/useApi";
import { customerName, productName, scoreLevel, timeAgo } from "../lib/format";

const titles = {
  "/": ["Dashboard", "Your business at a glance"],
  "/leads": ["Leads", "Customers waiting for a call"],
  "/calls": ["Calls done", "Customers you have already called"],
  "/followups": ["Follow-ups", "Stay on top of customer commitments"],
};

const NOTIFICATION_REFRESH_MS = 30000;
const POPUP_MS = 6000;
// Coming back to the tab counts as opening the dashboard, at most once
// in this interval.
const SEEN_MIN_INTERVAL_MS = 60000;

function badgeText(count) {
  return count > 99 ? "99+" : String(count);
}

export default function Layout({ session, onLogout, children }) {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const popover = useRef(null);
  const location = useLocation();
  const navigate = useNavigate();
  const [title, subtitle] =
    titles[location.pathname] || ["Lead details", "Customer record and conversation"];

  const token = session.access_token;
  const notifications = useApi("notifications", () => api.notifications(token));
  const items = notifications.data?.items || [];
  const { reload } = notifications;

  // New leads not yet looked at: "carried" arrived while the dashboard
  // was closed (reported when it opens), "live" arrived while it is open.
  const [carried, setCarried] = useState(0);
  const live = notifications.data?.unviewed_count || 0;
  const newLeads = carried + live;

  // The Instagram-style bubble under the bell.
  const [popup, setPopup] = useState(0);
  const lastSeenAt = useRef(0);
  const shownCount = useRef(0);

  // Token refreshes (about hourly) must not count as opening the dashboard.
  const tokenRef = useRef(token);
  const reloadRef = useRef(reload);
  useEffect(() => {
    tokenRef.current = token;
    reloadRef.current = reload;
  }, [token, reload]);

  const markSeen = useCallback(async () => {
    lastSeenAt.current = Date.now();

    try {
      const result = await api.markNotificationsSeen(tokenRef.current);
      setCarried((count) => count + (result.new_leads || 0));
      reloadRef.current();
    } catch {
      // Not set up yet (migration) or offline: the bell still works.
    }
  }, []);

  // Opening the dashboard (and coming back to the tab) resets the email
  // counter on the server and shows what came in meanwhile.
  useEffect(() => {
    markSeen();

    function onVisible() {
      if (
        document.visibilityState === "visible" &&
        Date.now() - lastSeenAt.current > SEEN_MIN_INTERVAL_MS
      ) {
        markSeen();
      }
    }

    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [markSeen]);

  // Pop the bubble whenever the count goes up.
  useEffect(() => {
    if (newLeads > shownCount.current) setPopup(newLeads);
    shownCount.current = newLeads;
  }, [newLeads]);

  useEffect(() => {
    if (!popup) return undefined;
    const timer = setTimeout(() => setPopup(0), POPUP_MS);
    return () => clearTimeout(timer);
  }, [popup]);

  // Refresh every 30 seconds instead of on every page change.
  useEffect(() => {
    const timer = setInterval(reload, NOTIFICATION_REFRESH_MS);
    return () => clearInterval(timer);
  }, [reload]);

  function toggleNotifications() {
    const opening = !notificationsOpen;
    setNotificationsOpen(opening);
    setPopup(0);

    // Looking at the list clears the badge.
    if (opening && newLeads > 0) {
      setCarried(0);
      shownCount.current = 0;
      markSeen().then(() => setCarried(0));
    }
  }

  // Close the popover when clicking outside it.
  useEffect(() => {
    if (!notificationsOpen) return undefined;

    function close(event) {
      if (!popover.current?.contains(event.target)) setNotificationsOpen(false);
    }

    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [notificationsOpen]);

  return (
    <div className="app-shell">
      <Sidebar
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onLogout={onLogout}
      />

      <div className="main-area">
        <header className="topbar">
          <button
            className="icon-button mobile-only"
            onClick={() => setSidebarOpen(true)}
            aria-label="Open navigation"
          >
            <Menu size={20} />
          </button>

          <div className="topbar-heading">
            <h1>{title}</h1>
            <p>{subtitle}</p>
          </div>

          <div className="topbar-actions" ref={popover}>
            <div className="bell-wrap">
              <button
                className={`icon-button bordered${newLeads > 0 ? " has-new" : ""}`}
                onClick={toggleNotifications}
                aria-label={newLeads > 0 ? `${newLeads} new leads` : "Latest leads"}
              >
                <Bell size={18} />
              </button>

              {newLeads > 0 && (
                <span key={newLeads} className="bell-badge" aria-hidden="true">
                  {badgeText(newLeads)}
                </span>
              )}

              {popup > 0 && !notificationsOpen && (
                <button
                  key={popup}
                  className="lead-bubble"
                  onClick={toggleNotifications}
                  aria-label={`${popup} new leads`}
                >
                  <MessageCircle size={15} fill="currentColor" strokeWidth={0} />
                  <span>{badgeText(popup)}</span>
                </button>
              )}
            </div>

            <div className="admin-chip">
              <div className="avatar">{(session.user.email || "A")[0].toUpperCase()}</div>
              <div className="admin-email">
                <strong>Administrator</strong>
                <span>{session.user.email}</span>
              </div>
            </div>

            {notificationsOpen && (
              <div className="notification-popover">
                <div className="popover-heading">
                  <strong>Latest activity</strong>
                  <span>{items.length} leads</span>
                </div>

                {notifications.error && <p className="error-text">{notifications.error}</p>}

                {items.length === 0 && !notifications.error && (
                  <p className="muted empty-small">No recent leads.</p>
                )}

                {items.map((item) => {
                  const level = scoreLevel(item.intent_score);

                  return (
                    <button
                      className="notification-item"
                      key={item.id}
                      onClick={() => {
                        setNotificationsOpen(false);
                        navigate(`/leads/${item.id}`);
                      }}
                    >
                      <span className="notification-copy">
                        <strong>{customerName(item.customers)}</strong>
                        <small>
                          {productName(item) || "Product enquiry"} · {timeAgo(item.last_message_at || item.created_at)}
                        </small>
                      </span>
                      <span className={`score-badge tone-${level.tone}`}>{item.intent_score ?? 0}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        </header>

        <main className="page-content">{children}</main>
      </div>
    </div>
  );
}
