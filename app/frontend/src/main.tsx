import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import { ConnectionFormPage, ConnectionsPage } from "./connections";
import { DefinitionPage, DefinitionsPage, RunPage } from "./pages";
import "./styles.css";
import { ErrorBoundary } from "./ui";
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
  if (m) return <RunPage runId={decodeURIComponent(m[1])} />;
  return <DefinitionsPage />;
}

function App() {
  const path = useHashPath();
  const [user, setUser] = useState<string | null>(null);
  const [connAdmin, setConnAdmin] = useState(false);
  useEffect(() => {
    api.me().then((r) => setUser(r.user), () => setUser(null));
    api.connectionsAccess().then((r) => setConnAdmin(r.admin), () => setConnAdmin(false));
  }, []);
  return (
    <>
      <header className="topbar">
        <a className="brand" href="#/">
          Data Reconciliation Studio
        </a>
        <nav className="nav">
          <a href="#/">Reconciliations</a>
          {connAdmin && <a href="#/connections">Connections</a>}
        </nav>
        {user && <span className="user">{user}</span>}
      </header>
      <main>
        <ErrorBoundary key={path}>
          <Route path={path} />
        </ErrorBoundary>
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
