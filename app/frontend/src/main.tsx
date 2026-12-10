import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api } from "./api";
import { DefinitionPage, DefinitionsPage, RunPage } from "./pages";
import "./styles.css";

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

function Route({ path }: { path: string }) {
  let m = path.match(/^\/definitions\/([^/]+)$/);
  if (m) return <DefinitionPage id={decodeURIComponent(m[1])} />;
  m = path.match(/^\/runs\/([^/]+)$/);
  if (m) return <RunPage runId={decodeURIComponent(m[1])} />;
  return <DefinitionsPage />;
}

function App() {
  const path = useHashPath();
  const [user, setUser] = useState<string | null>(null);
  useEffect(() => {
    api.me().then((r) => setUser(r.user), () => setUser(null));
  }, []);
  return (
    <>
      <header className="topbar">
        <a className="brand" href="#/">
          Data Reconciliation Studio
        </a>
        {user && <span className="user">{user}</span>}
      </header>
      <main>
        <Route path={path} />
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
