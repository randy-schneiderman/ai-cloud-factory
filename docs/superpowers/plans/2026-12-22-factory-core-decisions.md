# Factory core: decisions and open items

Decisions made while building plan 1 without stopping to ask, in the order they were made, each
with what it costs to change. Then the known small gaps, and what the next plans must pick up.

## Decisions

| # | Decision | Why | If it is wrong |
|---|---|---|---|
| 1 | A company spec holds only differences; the strict check runs on the combined result | nested required fields would reject partial specs | schema change |
| 2 | `false` in `catalog.approved` removes a default item | there was no way to un-approve one | small change |
| 3 | App names may be one character | the pattern refused a valid name | change a pattern |
| 4 | Creating an account and filling it are two roots, `account` and `boundary` | AWS and Azure cannot do both in one run | redesign of the cloud modules |
| 5 | Exceptions were first passed to `foundation`; replaced by 24 | | |
| 6 | Roots may hold `output` blocks | later steps need the results | none known |
| 7 | Commit trailers name the model that wrote the commit | accuracy | trivial |
| 8 | Catalog items must refuse unknown settings | "unknown settings are an error" | private catalogs must comply |
| 9 | Boundary IDs use a-z, 0-9 and hyphens, start with a letter and do not end in a hyphen | bucket name rules | no `_` or `.` in names |
| 10 | Duplicate source, network or policy names, and items of another cloud, are refused | the wrong one could be picked | easy to loosen |
| 11 | The date is passed into every check that needs one | same input, same result | none known |
| 12 | Item settings may not use `$ref`; `uses` stays within one cloud | no crashes or loops | authors repeat a little |
| 13 | Item settings may use only a fixed list of schema keywords | every rule an author writes is really enforced | add keywords on request |
| 14 | Rules on a setting wired from another item are the module's job | the value is not known at check time | none known |
| 15 | Setting and output names are lower case with underscores | they become Terraform names | change a pattern |
| 16 | AWS factory roots take their region from `factory_state.region`; Azure and GCP take subscription and project from the pipeline | those roots run before the account exists | small change |
| 17 | State fields are limited by patterns and written literally | Terraform reads backend values literally | none known |
| 18 | The handoff must carry the GCP provider name and the Azure tenant ID | sign-in needs them | small change |
| 19 | `account` always runs; a supplied Azure subscription is adopted by it (`existing_id`) | it would otherwise miss placement, access and protection | contract change |
| 20 | `foundation` receives the text of policy files | a module cannot read a path from another repo | small change |
| 21 | State region is required on AWS; the `uses` version must equal the version on disk | later steps fail without it; items call each other by relative path | small change |
| 22 | A deploy identity trusts one exact GitHub token subject, which includes the repo's ID numbers | the only form all three clouds match exactly; a re-created repo cannot inherit access | contract change; not proven live |
| 23 | Requests must therefore hold `team_repo_ids` | as above | as above |
| 24 | Guardrails are applied to each account, not at the top of a branch | an AWS deny above an account cannot be lifted for an exception | contract change |
| 25 | Azure networks live in the boundary's own subscription, so a networked boundary takes two requests | platform limit | none: it is a limit |
| 26 | Specs use friendly group names, matched to cloud IDs in `iam.groups` | formats differ per cloud | spec change |
| 27 | The company supplies the central audit log storage | it must exist before any boundary | contract change |
| 28 | On AWS, `boundary` creates the audit trail and `account`'s policy protects it; each account's email comes from the `org.account_email` pattern | platform limits | contract change |
| 29 | A deploy identity cannot change the company's network | the network is company owned | contract change |
| 30 | The Azure subnet join role is named `factory-subnet-join-<boundary id>` | items must be able to find it | rename |
| 31 | The Azure deploy identity has blob and queue data access across its own subscription | items that manage storage would fail | contract change |
| 32 | State stays recoverable for 30 days, by versioning plus soft delete on Azure and GCP | an identity that writes state can also damage it | a little extra storage |
| 33 | One company spec describes one cloud and never changes cloud | existing boundaries depend on it | add a way to switch |
| 34 | A null interview answer removes a setting; settings that stop applying are dropped | they could not be removed | small change |
| 35 | The factory's own identity is part of first-time setup; upgrading `factory_version` is a later step | design section 9 | none known |
| 36 | One copy of the interview questions ships inside the package | the installed command must find it | small change |
| 37 | `requests` takes `--today`, `foundation` does not; `interview --summary` prints the summary | only some results depend on the date; one procedure in the guide | small change |
| 38 | The published handoff and company spec come from the company's repo, protected main branch | a team must not approve itself | none known |
| 39 | An app is refused when its published handoff no longer matches the company spec | expired exceptions and revoked trust lived on | teams wait for a new handoff |
| 40 | Every `account` and `boundary` root writes its boundary ID, and later steps require it | one boundary's results could fill another | small change |
| 41 | GCP: `account` enables a fixed API list, `boundary` and items enable their own. Azure: a new workload role is added to `boundary`'s list | module authors could not tell | contract change; list not proven live |
| 42 | Partner Agreement billing on Azure is left out | the design says EA or MCA | add it back |
| 43 | The approved design was corrected in place, with a list of the changes in its section 12 | statements had become untrue | revert that commit |

Smaller limits set in the last fixes: catalog addresses may not hold a user name, password or
token, and `http://` and `file://` are refused; `locked` is refused on the factory's own items.

## Known small gaps

- Building and installing the package is untested.
- An app entry with both a blueprint and a solution gets one extra, misleading message.
- Only the first bad `settings` schema error of a catalog item is reported at a time.
- Deeply nested YAML merge keys (`<<:`) are slow to load; a repeated `<<:` is not reported.
- The message about two requests with the same boundary ID starts with the ID, not a file name.
- `load_item` does not repeat the same-cloud check on `uses`; `check_catalog` does it.
- Handoff problems use the handoff's own paths, which are close to the module outputs' names but not equal.
- The no-sharing test of the handoff does not cover `network`.
- Item settings: `if` without `then` or `else`, limits on mixed type lists and `[[` in patterns are accepted.
- The message for a refused catalog address does not mention user names (Azure DevOps copies one in).
- After a region or tag exception expires, the setup commands refuse until the request, the tags or the
  exception is changed. The message says so; the README and contracts do not.
- A company with one spec per cloud can have the same boundary ID in both, which the boundary ID check
  cannot tell apart. The contracts say this too strongly.
- The `exceptions` question says an exception ends on its expiry date. In the cloud it lasts until the
  setup commands are run again.
- Design section 8 still says the same spec always gives the same root file, and the app sample in 6.5
  has no `schema` line.
- `render_foundation` in the plan's Task 7 shows an old signature.

## For the next plans

- **2a Azure:** a lock on the deploy identity must be lifted at each factory version change; prove joining
  a subnet under the network team's read-only lock; teams cannot set diagnostic settings, so modules must;
  allow azurerm 5; prove a deleted state container can be restored.
- **2b AWS:** check early that seven guardrails plus trail protection fit the limits on control policies.
- **2c GCP:** labels are stricter than tags on other clouds; prove the API list.
- **3 Pipelines:** take `--published` and `--company` only from the company repo's protected main branch;
  run each root in an empty folder; run `account`, `boundary` and `handoff` again when an exception
  expires; check the plan for guardrails marked `pipeline`; protect mirrors and tags; set up the GitHub
  token subject on team repos; upgrade `factory_version`, which changes every deploy subject.
- **4 Live proof:** sign-in, backends, state recovery and everything marked "not yet proven live".
