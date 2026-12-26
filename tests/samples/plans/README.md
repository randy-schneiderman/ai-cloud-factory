# Sample plans

Each file is what `terraform show -json` 1.17.3 printed for a saved plan. `planned_values`, `prior_state`,
`configuration`, `relevant_attributes` and `checks`, which nothing here reads, are taken out.

| File | Made with |
|---|---|
| `changes.json` | `random`, `time` and `terraform_data`: every kind of change, over a real state |
| `deposed.json` | the same providers: an old copy left over by an apply that failed |
| `targeted.json`, `errored.json` | the same: a plan with `-target`, and one that stopped at a failed precondition |
| `aws.json`, `azure.json`, `gcp.json` | the cloud's provider (aws 6.75.0, azurerm 5.16.0, google 8.12.0) with made-up credentials and no cloud: only new resources |
| `action.json` | aws 6.75.0 in the same way: a resource that runs a provider action. The data sources it read are taken out |

No sample changes or deletes a cloud's resource, since that needs a real one. The tests write those
changes by hand, in the same form.
