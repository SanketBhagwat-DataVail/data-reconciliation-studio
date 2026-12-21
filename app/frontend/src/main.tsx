import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import { ConnectionFormPage, ConnectionsPage } from "./connections";
import { DefinitionsPage } from "./list";
import { DefinitionPage } from "./pages";
import { RunPage } from "./results";
import "./styles.css";
import { ErrorBoundary, Icon, type IconName } from "./ui";
import { WizardPage } from "./wizard";

function useHashPath(): string {
  const read = () => window.location.hash.replace(/^#/, "") || "/";
  const [path, setPath] = useState(read);
  useEffect(() => {
    const on = () => {
      setPath(read());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return path;
}

function Route({ path: full }: { path: string }) {
  const [path, query = ""] = full.split("?");
  const params = new URLSearchParams(query);
  if (path === "/new") return <WizardPage key={params.get("kind") ?? ""} kind={params.get("kind")} />;
  if (path === "/connections") return <ConnectionsPage />;
  if (path === "/connections/new") return <ConnectionFormPage />;
  const c = path.match(/^\/connections\/([^/]+)$/);
  if (c) return <ConnectionFormPage name={decodeURIComponent(c[1])} />;
  let m = path.match(/^\/definitions\/([^/]+)\/edit$/);
  if (m) return <WizardPage key={m[1]} definitionId={decodeURIComponent(m[1])} />;
  m = path.match(/^\/definitions\/([^/]+)$/);
  if (m)
    return (
      <DefinitionPage
        id={decodeURIComponent(m[1])}
        savedVersion={params.has("saved") ? Number(params.get("saved")) : undefined}
      />
    );
  m = path.match(/^\/runs\/([^/]+)$/);
  if (m) return <RunPage key={m[1]} runId={decodeURIComponent(m[1])} />;
  return <DefinitionsPage />;
}

type Theme = "system" | "light" | "dark";
const THEME_KEY = "recon-theme";
const THEMES: { key: Theme; icon: IconName; label: string }[] = [
  { key: "system", icon: "monitor", label: "Match system" },
  { key: "light", icon: "sun", label: "Light" },
  { key: "dark", icon: "moon", label: "Dark" },
];

function readTheme(): Theme {
  const t = localStorage.getItem(THEME_KEY);
  return t === "light" || t === "dark" ? t : "system";
}

function applyTheme(t: Theme) {
  if (t === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
}

applyTheme(readTheme());

function ThemeSwitch() {
  const [theme, setTheme] = useState<Theme>(readTheme);
  const set = (t: Theme) => {
    setTheme(t);
    applyTheme(t);
    if (t === "system") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, t);
  };
  return (
    <div className="theme-switch" role="radiogroup" aria-label="Colour theme">
      {THEMES.map((t) => (
        <button
          key={t.key}
          type="button"
          role="radio"
          aria-checked={theme === t.key}
          title={t.label}
          aria-label={t.label}
          onClick={() => set(t.key)}
        >
          <Icon name={t.icon} />
        </button>
      ))}
    </div>
  );
}

function initials(user: string) {
  const name = user.split("@")[0];
  const parts = name.split(/[._-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts[1]?.[0] ?? "")).toUpperCase() || "?";
}

function NavItem({ to, icon, label, active }: { to: string; icon: IconName; label: string; active: boolean }) {
  return (
    <a href={`#${to}`} className={active ? "active" : undefined} aria-current={active ? "page" : undefined} title={label}>
      <Icon name={icon} />
      <span className="nav-label">{label}</span>
    </a>
  );
}

function App() {
  const path = useHashPath();
  const [user, setUser] = useState<string | null>(null);
  const [connAdmin, setConnAdmin] = useState(false);
  useEffect(() => {
    api.me().then((r) => setUser(r.user), () => setUser(null));
    api.connectionsAccess().then((r) => setConnAdmin(r.admin), () => setConnAdmin(false));
  }, []);
  const inConnections = path.startsWith("/connections");
  return (
    <div className="shell">
      <a className="skip" href="#main" onClick={(e) => {
        e.preventDefault();
        document.getElementById("main")?.focus();
      }}>
        Skip to content
      </a>
      <header className="topbar">
        <a className="brand" href="#/">
          <span className="brand-mark">
            <Icon name="mark" />
          </span>
          Data Reconciliation Studio
        </a>
        <div className="topbar-end">
          <ThemeSwitch />
          {user && (
            <span className="user" title={user}>
              <span className="avatar" aria-hidden>
                {initials(user)}
              </span>
              <span className="user-name">{user}</span>
            </span>
          )}
        </div>
      </header>
      <div className="shell-body">
        <nav className="sidenav" aria-label="Main">
          <NavItem to="/" icon="list" label="Reconciliations" active={!inConnections} />
          {connAdmin && <NavItem to="/connections" icon="plug" label="Connections" active={inConnections} />}
        </nav>
        <main id="main" tabIndex={-1}>
          <div className="content">
            <ErrorBoundary key={path}>
              <Route path={path} />
            </ErrorBoundary>
          </div>
        </main>
      </div>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
