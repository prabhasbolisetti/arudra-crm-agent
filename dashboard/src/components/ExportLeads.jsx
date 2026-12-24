import { useEffect, useRef, useState } from "react";
import { CalendarDays, ChevronDown, Download, FileSpreadsheet } from "lucide-react";
import { api } from "../lib/api";

const OPTIONS = [
  { scope: "today", label: "Today's leads", hint: "Leads with a message today", Icon: CalendarDays },
  { scope: "all", label: "All leads", hint: "Every lead, newest first", Icon: FileSpreadsheet },
];

// "Download Excel" button with two choices: today's leads or all leads.
export default function ExportLeads({ token }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const wrapRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;

    function close(event) {
      if (event.type === "keydown" ? event.key === "Escape" : !wrapRef.current?.contains(event.target)) {
        setOpen(false);
      }
    }

    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  async function download(scope) {
    setOpen(false);
    setError("");
    setBusy(scope);

    try {
      await api.exportLeads(token, scope);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="export-wrap" ref={wrapRef}>
      <button
        className="secondary-button"
        onClick={() => setOpen((value) => !value)}
        disabled={Boolean(busy)}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <Download size={15} className={busy ? "pulse" : ""} />
        {busy ? "Preparing..." : "Download Excel"}
        <ChevronDown size={14} />
      </button>

      {open && (
        <div className="export-menu" role="menu">
          {OPTIONS.map(({ scope, label, hint, Icon }) => (
            <button key={scope} role="menuitem" onClick={() => download(scope)}>
              <Icon size={17} />
              <span>
                <strong>{label}</strong>
                <small>{hint}</small>
              </span>
            </button>
          ))}
        </div>
      )}

      {error && <p className="export-error" role="alert">{error}</p>}
    </div>
  );
}
