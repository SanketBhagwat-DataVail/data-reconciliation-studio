import { useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  type ConnectionAccess,
  type ConnectionField,
  type ConnectionTestResult,
  type ConnectionTypeSchema,
  type ConnectionView,
} from "./api";
import { Empty, ErrorState, Link, Loading, useLoad, when } from "./ui";

// ---------- list ----------

export function ConnectionsPage() {
  const [archived, setArchived] = useState(false);
  const [load, retry] = useLoad(() => api.connections(archived), [archived]);
  return (
    <>
      <header className="page-head split">
        <div>
          <h1>Connections</h1>
          <p className="sub">
            Sources and targets outside this workspace. Credentials are stored in Unity Catalog
            and are never shown again. Changes run as you, with your Unity Catalog privileges.
          </p>
        </div>
        <a className="btn primary" href="#/connections/new">
          Add connection
        </a>
      </header>
      <label className="check">
        <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} />{" "}
        Show archived
      </label>
      {load.state === "loading" && <Loading />}
      {load.state === "error" && (
        <ErrorState message={load.message} status={load.status} retry={retry} />
      )}
      {load.state === "ready" &&
        (load.data.items.length === 0 ? (
          <Empty title="No connections yet">
            <Link to="/connections/new">Add the first one</Link>.
          </Empty>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Owner</th>
                <th>Last test</th>
              </tr>
            </thead>
            <tbody>
              {load.data.items.map((c) => (
                <tr key={c.name}>
                  <td>
                    {c.managed ? (
                      <Link to={`/connections/${encodeURIComponent(c.name)}`}>{c.name}</Link>
                    ) : (
                      c.name
                    )}{" "}
                    {c.archived_at && <span className="badge muted">Archived</span>}
                    {!c.managed && <div className="hint">Not managed by this app</div>}
                  </td>
                  <td>{c.type_label}</td>
                  <td className="small">{c.owner ?? "—"}</td>
                  <td className="small">
                    {c.last_test ? (
                      <>
                        <span className={`badge ${c.last_test.ok ? "ok" : "bad"}`}>
                          {c.last_test.ok ? "Connected" : "Failed"}
                        </span>{" "}
                        {when(c.last_test.at)}
                      </>
                    ) : (
                      "Not tested"
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
    </>
  );
}

// ---------- add / edit ----------

type Values = Record<string, string>;

function visible(f: ConnectionField, values: Values, fields: ConnectionField[]): boolean {
  if (!f.show_if) return true;
  const dep = fields.find((x) => x.key === f.show_if!.field);
  return (values[f.show_if.field] ?? dep?.default ?? "") === f.show_if.equals;
}

function defaults(t: ConnectionTypeSchema): Values {
  const v: Values = {};
  for (const f of t.fields) if (f.default !== undefined) v[f.key] = f.default;
  return v;
}

export function ConnectionFormPage({ name }: { name?: string }) {
  const editing = name !== undefined;
  const [load, retry] = useLoad(
    () =>
      Promise.all([
        api.connectionTypes(),
        editing ? api.connection(name) : Promise.resolve(null as ConnectionView | null),
      ]),
    [name],
  );
  if (load.state === "loading") return <Loading />;
  if (load.state === "error")
    return <ErrorState message={load.message} status={load.status} retry={retry} />;
  const [types, existing] = load.data;
  return <ConnectionForm key={name ?? "new"} types={types} existing={existing} />;
}

function ConnectionForm({
  types,
  existing,
}: {
  types: ConnectionTypeSchema[];
  existing: ConnectionView | null;
}) {
  const [typeKey, setTypeKey] = useState(existing?.type ?? types[0]?.key ?? "");
  const type = types.find((t) => t.key === typeKey)!;
  const [name, setName] = useState(existing?.name ?? "");
  const [values, setValues] = useState<Values>(() => ({
    ...defaults(type),
    ...(existing?.values ?? {}),
  }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; status?: number } | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [view, setView] = useState<ConnectionView | null>(existing);
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<ConnectionTestResult | null>(null);

  const runTest = async (conn: string) => {
    setTesting(true);
    setTest(null);
    try {
      setTest(await api.testConnection(conn));
    } catch (e) {
      const err = e as ApiError;
      setTest({ ok: false, message: err.message, steps: [], seconds: 0 });
    } finally {
      setTesting(false);
    }
  };

  const pickType = (k: string) => {
    setTypeKey(k);
    setValues(defaults(types.find((t) => t.key === k)!));
    setFieldErrors({});
  };

  const submit = async () => {
    setBusy(true);
    setError(null);
    setFieldErrors({});
    const shown: Values = {};
    for (const f of type.fields) if (visible(f, values, type.fields) && values[f.key] !== undefined) shown[f.key] = values[f.key];
    try {
      const saved = existing
        ? await api.updateConnection(existing.name, shown)
        : await api.createConnection({ type: type.key, name, values: shown });
      // Secrets are cleared after every save: they are never kept in the page.
      setValues((v) => {
        const next = { ...v };
        for (const f of type.fields) if (f.kind === "secret") delete next[f.key];
        return next;
      });
      setView(saved);
      if (existing) void runTest(saved.name);
      // A new connection opens its own page, which runs the test (see below).
      if (!existing) window.location.hash = `#/connections/${encodeURIComponent(saved.name)}?saved=1`;
    } catch (e) {
      const err = e as ApiError;
      const errs = (err.body as { errors?: Record<string, string> } | null)?.errors;
      if (errs) setFieldErrors(errs);
      setError({ message: err.message, status: err.status });
    } finally {
      setBusy(false);
    }
  };

  const archive = async (restore: boolean) => {
    if (!view) return;
    setBusy(true);
    setError(null);
    try {
      setView(await api.archiveConnection(view.name, restore));
    } catch (e) {
      const err = e as ApiError;
      setError({ message: err.message, status: err.status });
    } finally {
      setBusy(false);
    }
  };

  const saved = new URLSearchParams(window.location.hash.split("?")[1] ?? "").has("saved");
  const autoTested = useRef(false);
  useEffect(() => {
    if (saved && existing?.managed && !autoTested.current) {
      autoTested.current = true;
      void runTest(existing.name);
    }
  }, [saved, existing]);

  return (
    <>
      <header className="page-head">
        <p className="small">
          <Link to="/connections">Connections</Link> /
        </p>
        <h1>{existing ? existing.name : "Add connection"}</h1>
        <p className="sub">
          {existing
            ? `${existing.type_label} · owner ${existing.owner ?? "—"}`
            : "Pick the kind of system, then fill in how to reach it and how to sign in."}
        </p>
      </header>

      {saved && !error && (
        <div className="state" role="status">
          Saved. The secret is stored in Unity Catalog and won't be shown again.
        </div>
      )}
      {view?.archived_at && (
        <div className="state" role="status">
          Archived {when(view.archived_at)}. It's hidden from new checks; checks that use it still
          run.
        </div>
      )}

      <section className="panel">
        {!existing && (
          <div className="two">
            <label className="field">
              <span>Type</span>
              <select value={typeKey} onChange={(e) => pickType(e.target.value)}>
                {types.map((t) => (
                  <option key={t.key} value={t.key}>
                    {t.label}
                  </option>
                ))}
              </select>
              <span className="hint">{type.description}</span>
            </label>
            <label className="field">
              <span>Name</span>
              <input
                value={name}
                onChange={(e) => setName(e.target.value.toLowerCase())}
                placeholder="e.g. sales_sqlserver"
              />
              <span className="hint">
                Lowercase letters, digits and _.
                {type.foreign_catalog && " Its tables appear in a catalog with the same name."}
              </span>
              {fieldErrors.name && <span className="field-error">{fieldErrors.name}</span>}
            </label>
          </div>
        )}
        <div className="two">
          {type.fields
            .filter((f) => visible(f, values, type.fields))
            .map((f) => (
              <FieldInput
                key={f.key}
                field={f}
                value={values[f.key] ?? ""}
                editing={!!existing}
                error={fieldErrors[f.key]}
                onChange={(v) => setValues((old) => ({ ...old, [f.key]: v }))}
              />
            ))}
        </div>
        {error && (
          <p className="error-text" role="alert">
            {error.message}
          </p>
        )}
        <div className="actions">
          <button className="btn primary" disabled={busy || (!existing && !name)} onClick={submit}>
            {busy ? "Saving…" : existing ? "Save changes" : "Add connection"}
          </button>
          {view && (
            <button className="btn" disabled={busy} onClick={() => archive(!!view.archived_at)}>
              {view.archived_at ? "Restore" : "Archive"}
            </button>
          )}
          {view?.managed && (
            <button className="btn" disabled={busy || testing} onClick={() => runTest(view.name)}>
              {testing ? "Testing…" : "Test connection"}
            </button>
          )}
          {!existing && <span className="hint">The connection is tested when it is saved.</span>}
        </div>
        <TestOutcome testing={testing} test={test} last={view?.last_test ?? null} />
      </section>
      {existing?.managed && <AccessPanel name={existing.name} />}
    </>
  );
}

function AccessPanel({ name }: { name: string }) {
  const [load, retry] = useLoad(() => api.connectionAccess(name), [name]);
  const [access, setAccess] = useState<ConnectionAccess | null>(null);
  const [principal, setPrincipal] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const data = access ?? (load.state === "ready" ? load.data : null);

  const change = async (who: string, grant: boolean) => {
    setBusy(true);
    setError(null);
    try {
      setAccess(await api.changeConnectionAccess(name, who, grant));
      if (grant) setPrincipal("");
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <h2>Who can compare with it</h2>
      <p className="hint">
        Gives USE CONNECTION
        {data?.catalog ? ", and USE CATALOG, USE SCHEMA and SELECT on its catalog" : ""}. They can
        then pick its tables in the wizard. Grants are made as you, in Unity Catalog.
      </p>
      {load.state === "loading" && <Loading />}
      {load.state === "error" && (
        <ErrorState message={load.message} status={load.status} retry={retry} />
      )}
      {data && data.items.length === 0 && <p className="small">Nobody has been given access yet.</p>}
      {data && data.items.length > 0 && (
        <table className="grid">
          <thead>
            <tr>
              <th>User, group or service principal</th>
              <th>Access</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {data.items.map((r) => (
              <tr key={r.principal}>
                <td>{r.principal}</td>
                <td>
                  {r.complete ? (
                    <span className="badge ok">Can compare</span>
                  ) : (
                    <>
                      <span className="badge warn">Partial</span>{" "}
                      <span className="small">missing {r.missing.join(", ")}</span>
                    </>
                  )}
                </td>
                <td>
                  {!r.complete && (
                    <button className="btn" disabled={busy} onClick={() => change(r.principal, true)}>
                      Complete
                    </button>
                  )}{" "}
                  <button className="btn" disabled={busy} onClick={() => change(r.principal, false)}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="actions">
        <input
          value={principal}
          onChange={(e) => setPrincipal(e.target.value)}
          placeholder="user@example.com or a group name"
          aria-label="User, group or service principal"
        />
        <button
          className="btn primary"
          disabled={busy || !principal.trim()}
          onClick={() => change(principal.trim(), true)}
        >
          {busy ? "Saving…" : "Give access"}
        </button>
      </div>
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

function TestOutcome({
  testing,
  test,
  last,
}: {
  testing: boolean;
  test: ConnectionTestResult | null;
  last: ConnectionView["last_test"];
}) {
  if (testing)
    return (
      <p className="state" role="status">
        Testing the connection… this can take up to a minute while the warehouse starts.
      </p>
    );
  if (test)
    return (
      <div className="state" role={test.ok ? "status" : "alert"}>
        <p>
          <span className={`badge ${test.ok ? "ok" : "bad"}`}>{test.ok ? "Connected" : "Failed"}</span>{" "}
          {test.message}
        </p>
        {test.steps.length > 0 && (
          <ul className="small">
            {test.steps.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ul>
        )}
      </div>
    );
  if (last)
    return (
      <p className="small">
        Last test {when(last.at)}:{" "}
        <span className={`badge ${last.ok ? "ok" : "bad"}`}>{last.ok ? "Connected" : "Failed"}</span>{" "}
        {last.message}
      </p>
    );
  return null;
}

function FieldInput({
  field: f,
  value,
  editing,
  error,
  onChange,
}: {
  field: ConnectionField;
  value: string;
  editing: boolean;
  error?: string;
  onChange: (v: string) => void;
}) {
  let input;
  if (f.kind === "choice") {
    input = (
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {f.choices!.map((c) => (
          <option key={c.value} value={c.value}>
            {c.label}
          </option>
        ))}
      </select>
    );
  } else if (f.kind === "boolean") {
    input = (
      <select value={value || "false"} onChange={(e) => onChange(e.target.value)}>
        <option value="false">No</option>
        <option value="true">Yes</option>
      </select>
    );
  } else {
    input = (
      <input
        type={f.kind === "secret" ? "password" : "text"}
        autoComplete={f.kind === "secret" ? "new-password" : "off"}
        inputMode={f.kind === "number" ? "numeric" : undefined}
        value={value}
        placeholder={
          f.kind === "secret" ? (editing ? "Enter it again to save any change" : "Set") : undefined
        }
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }
  return (
    <label className="field">
      <span>
        {f.label}
        {!f.required && " (optional)"}
      </span>
      {input}
      {(f.help || (f.kind === "secret" && editing)) && (
        <span className="hint">
          {f.kind === "secret" && editing
            ? "Never shown. Unity Catalog needs it again with every change; entering a new one rotates it."
            : f.help}
        </span>
      )}
      {error && <span className="field-error">{error}</span>}
    </label>
  );
}
