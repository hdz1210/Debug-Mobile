import { useState, type FormEvent } from "react";
import { normalizeHost } from "../../lib/tls-failure";
import { IconClose, IconGlobe, IconTrash } from "../common/Icons";

type PassthroughPanelProps = {
  open: boolean;
  hosts: string[];
  autoEnabled: boolean;
  onAutoChange: (enabled: boolean) => void;
  isSaving: boolean;
  error: string | null;
  onSave: (hosts: string[]) => void;
  onClose: () => void;
};

export function PassthroughPanel({
  open,
  hosts,
  autoEnabled,
  onAutoChange,
  isSaving,
  error,
  onSave,
  onClose,
}: PassthroughPanelProps) {
  const [draft, setDraft] = useState("");

  if (!open) {
    return null;
  }

  const handleAdd = (event: FormEvent) => {
    event.preventDefault();
    const host = normalizeHost(draft);
    if (!host) return;
    if (!hosts.includes(host)) {
      onSave([...hosts, host]);
    }
    setDraft("");
  };

  return (
    <div className="dialog-backdrop" role="presentation">
      <section
        className="passthrough-panel dialog-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="passthrough-title"
      >
        <header className="dialog-header">
          <div className="dialog-header-title">
            <IconGlobe size={16} className="dialog-header-icon" />
            <div>
              <p className="eyebrow">Proxy</p>
              <h2 id="passthrough-title">Passthrough hosts</h2>
            </div>
          </div>
          <button
            className="dialog-close-btn"
            type="button"
            aria-label="Close"
            onClick={onClose}
          >
            <IconClose size={14} />
          </button>
        </header>

        <div className="dialog-body passthrough-body">
          <p className="passthrough-intro">
            HTTPS traffic to these hosts and their subdomains is forwarded
            without decryption. Use this for apps that pin their certificate:
            they stay online, but their requests to these hosts are not captured.
            Changes apply to new connections right away.
          </p>

          <label className="passthrough-auto">
            <input
              type="checkbox"
              checked={autoEnabled}
              disabled={isSaving}
              onChange={(event) => onAutoChange(event.currentTarget.checked)}
            />
            <span>
              <strong>Add hosts automatically</strong>
              <span className="passthrough-auto-hint">
                When the device refuses the proxy certificate for a host, add it
                here so the app's next attempt goes through.
              </span>
            </span>
          </label>

          <form className="passthrough-add" onSubmit={handleAdd}>
            <input
              className="text-input"
              type="text"
              placeholder="api.example.com"
              aria-label="Host to pass through"
              value={draft}
              disabled={isSaving}
              onChange={(event) => setDraft(event.currentTarget.value)}
            />
            <button
              className="button"
              type="submit"
              disabled={isSaving || !normalizeHost(draft)}
            >
              Add host
            </button>
          </form>

          {error ? (
            <p className="history-error" role="alert">
              {error}
            </p>
          ) : null}

          {hosts.length === 0 ? (
            <p className="detail-empty">
              No passthrough hosts. Every HTTPS connection is decrypted.
            </p>
          ) : (
            <ul className="passthrough-list">
              {hosts.map((host) => (
                <li key={host}>
                  <code>{host}</code>
                  <button
                    className="button button-subtle history-action-btn danger"
                    type="button"
                    disabled={isSaving}
                    aria-label={`Remove ${host}`}
                    onClick={() => onSave(hosts.filter((entry) => entry !== host))}
                  >
                    <IconTrash size={12} />
                    <span>Remove</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        <footer className="dialog-footer">
          <button className="button" type="button" onClick={onClose}>
            Close
          </button>
        </footer>
      </section>
    </div>
  );
}
