# Power BI setup for Data Reconciliation Studio

For the Power BI / Fabric administrator. Data Reconciliation Studio compares the numbers in your semantic models (measures by dimensions, for example Sales by Month × Region) with the same numbers computed from the Databricks tables they are built on. It reads the models through the Power BI REST API, as a Microsoft Entra **service principal**. It only runs DAX queries; it never changes a model, a report or a workspace.

You need to do four things, about 15 minutes in all.

## 1. Register the service principal

In Microsoft Entra ID → App registrations, create an app registration (single tenant), for example `recon-studio-pbi`, and a client secret for it. No API permissions are needed: Power BI access for service principals is controlled by the tenant settings below, not by API permissions.

Put the app registration in a security group, for example `sg-recon-studio-pbi`.

Send the Databricks administrator the **tenant ID**, the **client ID** and the **secret** through your usual secret channel. They store it in a Unity Catalog connection; nobody can read it back from there. Note the secret's expiry date: it has to be rotated before then (it's a two-minute change on the Databricks side).

## 2. Tenant settings

In the Power BI / Fabric admin portal → Tenant settings, enable for **the security group only**, not the whole organisation:

| Setting (section) | Why |
|---|---|
| *Service principals can use Fabric APIs* (Developer settings). Older tenants call it *Allow service principals to use Power BI APIs* | Lets the service principal call the REST API at all |
| *Dataset Execute Queries REST API* (Integration settings). Newer tenants call it *Semantic Model Execute Queries REST API* | Lets it run DAX queries against models |

Changes to tenant settings can take up to 15 minutes to apply.

## 3. Workspace access

Add the service principal to each workspace whose models should be checked (Workspace → Manage access → add the app by name):

- **Contributor** (recommended), or Member. This lets it query every model in the workspace.
- Viewer is not enough on its own. Viewer plus **Build** permission on a specific model also works, if you prefer to grant per model.

The app only sees workspaces the service principal is a member of. Removing it from a workspace stops all checks on that workspace's models.

## 4. Licences and capacity

- The workspace must be on a capacity (Fabric F-SKU, Premium, or a trial) **or** be a Pro workspace. The service principal itself needs no licence.
- XMLA endpoints are **not** needed.
- Below F64, the people who publish or view reports still need Power BI Pro, as usual. Nothing changes for them.

## What is supported

| | |
|---|---|
| Import models | Yes (tested) |
| DirectQuery and composite models | Supported by Execute Queries; not yet tested with the app. The queries then run against your source database |
| Models with **row-level security (RLS)** roles | **Not yet.** Power BI refuses Execute Queries from a service principal on any model that has RLS defined, even though RLS would not filter it. The app says so when a model is picked |
| Models with **single sign-on (SSO)** to the data source | No, for the same reason |
| Measure definitions (DAX) | Not readable: Power BI hides the `Expression` of measures from a service principal. The app recognises time-intelligence measures (YTD, prior year…) by name and warns about them; nothing else depends on the DAX |

The app compares **unfiltered** data: a service principal with a workspace role above Viewer is not subject to RLS, so the numbers are the model's totals, not what a given user sees.

## Load on your tenant

- Power BI allows each identity **120 Execute Queries requests per minute**. The app paces each run at 100 a minute and waits when Power BI asks it to. A typical check takes a handful of requests (one per page of up to 100,000 rows, plus the model's refresh history).
- Queries run on the workspace's capacity like any report query. Checks are usually scheduled after the nightly refresh.
- The app records with each run which model, which DAX query, which identity and which refresh it compared, so any result can be traced back.

## Checklist

- [ ] App registration and client secret created; expiry date noted
- [ ] App in a security group
- [ ] Both tenant settings enabled for that group
- [ ] Service principal added as Contributor to the workspaces to check
- [ ] Workspaces are on a capacity or Pro
- [ ] Tenant ID, client ID and secret sent to the Databricks administrator
