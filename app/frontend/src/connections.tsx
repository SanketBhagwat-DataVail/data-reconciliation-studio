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
import {
  Breakable,
  Button,
  ButtonLink,
  Card,
  Empty,
  ErrorState,
  Field,
  Icon,
  Link,
  Notice,
  PageHeader,
  Select,
  Skeleton,
  Spinner,
  Table,
  ago,
  useLoad,
  when,
  type IconName,
} from "./ui";

/** The result of a connection test: a word plus an icon. */
function TestBadge({ ok }: { ok: boolean }) {
  return (
    <span className={`badge ${ok ? "ok" : "bad"}`}>
      <Icon name={ok ? "passed" : "failed"} /> {ok ? "Connected" : "Failed"}
    </span>
  );
}

// ---------- list ----------

export function ConnectionsPage() {
  const [archived, setArchived] = useState(false);
  const [load, retry] = useLoad(() => api.connections(archived), [archived]);
  const add = (
    <ButtonLink variant="primary" href="#/connections/new">
      Add connection
    </ButtonLink>
  );
  const items = load.state === "ready" ? load.data.items : [];
  const managed = items.filter((c) => c.managed);
  const others = items.filter((c) => !c.managed);
  return (
    <>
      <PageHeader
        title="Connections"
        description="Sources and targets outside this workspace. Credentials are stored in Unity Catalog and are never shown again. Changes run as you, with your Unity Catalog privileges."
        actions={add}
      />
      <div className="toolbar spaced">
        <label className="check">
          <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          <span>Show archived</span>
        </label>
        {load.state === "ready" && (
          <span className="hint toolbar-count" role="status">
            {managed.length === 1 ? "1 connection" : `${managed.length} connections`}
          </span>
        )}
      </div>
      {load.state === "loading" && (
        <Card>
          <Skeleton lines={5} />
        </Card>
      )}
      {load.state === "error" && <ErrorState message={load.message} status={load.status} retry={retry} />}
      {load.state === "ready" &&
        (managed.length === 0 ? (
          <Empty title="No connections yet" action={add}>
            Add one to compare data from SQL Server, Power BI or Fabric. Tables in this workspace need
            no connection.
          </Empty>
        ) : (
          <Table page>
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Owner</th>
                <th>Last test</th>
              </tr>
            </thead>
            <tbody>
              {managed.map((c) => (
                <tr key={c.name} className={c.archived_at ? "row-muted" : undefined}>
                  <td>
                    <span className="def-name">
                      <Link to={`/connections/${encodeURIComponent(c.name)}`}>
                        <Breakable text={c.name} />
                      </Link>
                    </span>{" "}
                    {c.archived_at && (
                      <span className="badge muted">
                        <Icon name="none" /> Archived
                      </span>
                    )}
                  </td>
                  <td>{c.type_label}</td>
                  <td className="small wrap-any">{c.owner ?? "—"}</td>
                  <td>
                    {c.last_test ? (
                      <>
                        <TestBadge ok={c.last_test.ok} />
                        <div className="hint" title={when(c.last_test.at)}>
                          {ago(c.last_test.at)}
                        </div>
                        {!c.last_test.ok && (
                          <div className="hint clamp" title={c.last_test.message}>
                            {c.last_test.message}
                          </div>
                        )}
                      </>
                    ) : (
                      <span className="badge muted">
                        <Icon name="none" /> Not tested
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        ))}
      <Systems />
      {others.length > 0 && (
        <details className="others">
          <summary>
            {others.length === 1 ? "1 other connection" : `${others.length} other connections`} in this
            workspace, not managed by this app
          </summary>
          <Table page className="compact">
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Owner</th>
              </tr>
            </thead>
            <tbody>
              {others.map((c) => (
                <tr key={c.name}>
                  <td className="wrap-any">{c.name}</td>
                  <td>{c.type_label}</td>
                  <td className="small wrap-any">{c.owner ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        </details>
      )}
    </>
  );
}

// What the app can compare today, and what is planned (PLAN.md §7). Planned ones do nothing.
const SYSTEMS: { name: string; what: string; icon: IconName; ready: boolean }[] = [
  { name: "Databricks", what: "Tables and views in Unity Catalog. No connection needed", icon: "mark", ready: true },
  { name: "SQL Server", what: "Tables, read where they are", icon: "database", ready: true },
  { name: "Power BI and Fabric", what: "Measures of a semantic model", icon: "chart", ready: true },
  { name: "Oracle, Snowflake", what: "Tables", icon: "database", ready: false },
  { name: "Files", what: "CSV, Excel and Parquet", icon: "file", ready: false },
  { name: "Qlik, Tableau", what: "Measures of a data model", icon: "chart", ready: false },
];

function Systems() {
  return (
    <section aria-label="Supported systems">
      <h2>What you can compare</h2>
      <ul className="systems">
        {SYSTEMS.map((s) => (
          <li key={s.name} className={`panel${s.ready ? "" : " planned"}`}>
            <Icon name={s.icon} />
            <div>
              <strong>{s.name}</strong>
              <div className="hint">{s.what}</div>
            </div>
            <span className={`badge ${s.ready ? "ok" : "muted"}`}>
              <Icon name={s.ready ? "passed" : "queued"} /> {s.ready ? "Available" : "Planned"}
            </span>
          </li>
        ))}
      </ul>
    </section>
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
  if (load.state === "loading")
    return (
      <>
        <PageHeader
          crumbs={[{ label: "Connections", to: "/connections" }, { label: name ?? "Add connection" }]}
          title={name ?? "Add connection"}
        />
        <Card>
          <Skeleton lines={6} />
        </Card>
      </>
    );
  if (load.state === "error")
    return load.status === 404 ? (
      <Empty title="Connection not found" action={<Link to="/connections">Back to the connections</Link>}>
        It doesn't exist, or you can't see it.
      </Empty>
    ) : (
      <ErrorState message={load.message} status={load.status} retry={retry} />
    );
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
      <PageHeader
        crumbs={[
          { label: "Connections", to: "/connections" },
          { label: existing ? existing.name : "Add connection" },
        ]}
        title={existing ? existing.name : "Add connection"}
        description={
          existing
            ? `${existing.type_label} · owner ${existing.owner ?? "—"}`
            : "Pick the kind of system, then fill in how to reach it and how to sign in."
        }
        actions={
          view && (
            <>
              <Button disabled={busy} onClick={() => archive(!!view.archived_at)}>
                {view.archived_at ? "Restore" : "Archive"}
              </Button>
              {view.managed && (
                <Button disabled={busy || testing} onClick={() => runTest(view.name)}>
                  {testing ? "Testing…" : "Test connection"}
                </Button>
              )}
            </>
          )
        }
      />

      {saved && !error && (
        <Notice tone="success" title="Connection added">
          The secret is stored in Unity Catalog and won't be shown again.
        </Notice>
      )}
      {view?.archived_at && (
        <Notice title={`Archived ${when(view.archived_at)}`}>
          It's hidden from new checks. Checks that already use it still run.
        </Notice>
      )}
      <TestOutcome testing={testing} test={test} last={view?.last_test ?? null} />

      <Card title={existing ? "Settings" : undefined}>
        {!existing && (
          <div className="two pairs">
            <Field label="Type" help={type.description}>
              <Select value={typeKey} onChange={(e) => pickType(e.target.value)}>
                {types.map((t) => (
                  <option key={t.key} value={t.key}>
                    {t.label}
                  </option>
                ))}
              </Select>
            </Field>
            <Field
              label="Name"
              error={fieldErrors.name}
              help={`Lowercase letters, digits and _.${
                type.foreign_catalog ? " Its tables appear in a catalog with the same name." : ""
              }`}
            >
              <input
                value={name}
                onChange={(e) => setName(e.target.value.toLowerCase())}
                placeholder="e.g. sales_sqlserver"
                autoComplete="off"
                spellCheck={false}
              />
            </Field>
          </div>
        )}
        <div className="two pairs">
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
          <Notice tone="error" title={existing ? "Not saved" : "The connection was not added"}>
            {error.message}
          </Notice>
        )}
        <div className="actions">
          <Button variant="primary" disabled={busy || (!existing && !name)} onClick={submit}>
            {busy ? "Saving…" : existing ? "Save changes" : "Add connection"}
          </Button>
          {!existing && <ButtonLink href="#/connections">Cancel</ButtonLink>}
          <span className="hint">The connection is tested when it is saved.</span>
        </div>
      </Card>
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
    <Card title="Who can compare with it">
      <p className="hint">
        Gives USE CONNECTION
        {data?.catalog ? ", and USE CATALOG, USE SCHEMA and SELECT on its catalog" : ""}. They can
        then pick its {data && !data.catalog ? "models" : "tables"} when they set up a check. Grants
        are made as you, in Unity Catalog.
      </p>
      {load.state === "loading" && <Skeleton lines={3} />}
      {load.state === "error" && (
        <ErrorState message={load.message} status={load.status} retry={retry} />
      )}
      {data && data.items.length === 0 && <p>Nobody has been given access yet.</p>}
      {data && data.items.length > 0 && (
        <Table page>
          <thead>
            <tr>
              <th>User, group or service principal</th>
              <th>Access</th>
              <th>
                <span className="sr-only">Change access</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((r) => (
              <tr key={r.principal}>
                <td className="wrap-any">{r.principal}</td>
                <td>
                  {r.complete ? (
                    <span className="badge ok">
                      <Icon name="passed" /> Can compare
                    </span>
                  ) : (
                    <>
                      <span className="badge warn">
                        <Icon name="notCompared" /> Partial
                      </span>
                      <div className="hint">Missing {r.missing.join(", ")}</div>
                    </>
                  )}
                </td>
                <td className="row-action">
                  <div className="row-buttons">
                    {!r.complete && (
                      <Button
                        size="small"
                        disabled={busy}
                        aria-label={`Give ${r.principal} the missing privileges`}
                        onClick={() => change(r.principal, true)}
                      >
                        Complete
                      </Button>
                    )}
                    <Button
                      size="small"
                      variant="danger"
                      disabled={busy}
                      aria-label={`Remove access for ${r.principal}`}
                      onClick={() => {
                        if (window.confirm(`Remove access to ${name} for ${r.principal}?`))
                          void change(r.principal, false);
                      }}
                    >
                      Remove
                    </Button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      {data && (
        <form
          className="give-access"
          onSubmit={(e) => {
            e.preventDefault();
            if (principal.trim() && !busy) void change(principal.trim(), true);
          }}
        >
          <Field label="User, group or service principal">
            <input
              value={principal}
              onChange={(e) => setPrincipal(e.target.value)}
              placeholder="user@example.com or a group name"
              autoComplete="off"
              spellCheck={false}
            />
          </Field>
          <Button type="submit" disabled={busy || !principal.trim()}>
            {busy ? "Saving…" : "Give access"}
          </Button>
        </form>
      )}
      {error && (
        <Notice tone="error" title="Access was not changed">
          {error}
        </Notice>
      )}
    </Card>
  );
}

/** The badge or title already says "Connected". */
const afterVerdict = (message: string) => message.replace(/^Connected\.\s*/, "");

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
      <Card className="test-outcome">
        <div role="status">
          <Spinner /> Testing the connection… This can take up to a minute while the warehouse starts.
        </div>
      </Card>
    );
  if (test)
    return (
      <Notice tone={test.ok ? "success" : "error"} title={test.ok ? "Connected" : "The test failed"}>
        {afterVerdict(test.message)}
        {test.steps.length > 0 && (
          <>
            {!test.ok && <div className="hint got-through">What worked before it failed:</div>}
            <ul className="steps-done">
              {test.steps.map((s) => (
                <li key={s}>
                  <Icon name="check" /> {s}
                </li>
              ))}
            </ul>
          </>
        )}
      </Notice>
    );
  if (last)
    return (
      <Card className="test-outcome">
        <TestBadge ok={last.ok} /> <span className="hint">Last test {when(last.at)}</span>
        <div className="wrap-any">{afterVerdict(last.message)}</div>
      </Card>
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
      <Select value={value} onChange={(e) => onChange(e.target.value)}>
        {f.choices!.map((c) => (
          <option key={c.value} value={c.value}>
            {c.label}
          </option>
        ))}
      </Select>
    );
  } else if (f.kind === "boolean") {
    input = (
      <Select value={value || "false"} onChange={(e) => onChange(e.target.value)}>
        <option value="false">No</option>
        <option value="true">Yes</option>
      </Select>
    );
  } else {
    input = (
      <input
        type={f.kind === "secret" ? "password" : "text"}
        className={f.kind === "guid" ? "mono" : undefined}
        autoComplete={f.kind === "secret" ? "new-password" : "off"}
        spellCheck={false}
        inputMode={f.kind === "number" ? "numeric" : undefined}
        aria-invalid={error ? true : undefined}
        value={value}
        placeholder={
          f.kind === "secret" && editing ? "Enter it again to save any change" : undefined
        }
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }
  return (
    <Field
      label={
        <>
          {f.label}
          {!f.required && " (optional)"}
        </>
      }
      error={error}
      help={
        f.kind === "secret" && editing
          ? "Never shown. Unity Catalog needs it again with every change; entering a new one rotates it."
          : f.help
      }
    >
      {input}
    </Field>
  );
}
