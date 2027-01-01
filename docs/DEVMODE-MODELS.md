# Model registry (`dev-models.json`)
`brain dev` reads one operator-owned registry file, `dev-models.json`, in the same directory as `borg-settings.json` (the parent of the swarm store). There is no built-in registry: with no file there is no selection, and `brain dev models` fails naming the expected path. Any error refuses the whole file.
## Example
```json
{
  "version": 1,
  "policy": {"disabledFamilies": ["example-blocked-family"], "roles": {
    "implementer": {"capabilities": ["code", "tools"], "prefer": ["example-provider/model-a"]},
    "corrector": {"capabilities": ["code", "tools"], "prefer": []},
    "reviewer": {"capabilities": ["review"], "prefer": ["example-provider/model-b"]}}},
  "models": [
    {"id": "example-provider/model-a", "family": "example-family-a", "tier": "economy", "capabilities": ["code", "tools", "review"], "contextTokens": 128000, "price": {"input": 0.11, "cachedInput": 0.01, "output": 0.41}, "billing": "metered", "trainsOnData": false, "source": "operator", "observed": "2027-01-01"},
    {"id": "example-provider/model-b", "family": "example-family-b", "tier": "economy", "capabilities": ["code", "review"], "contextTokens": 128000, "price": {"input": 0.21, "cachedInput": null, "output": 0.81}, "billing": "metered", "trainsOnData": false, "source": "operator", "observed": "2027-01-01"},
    {"id": "example-provider/model-c", "family": "example-family-c", "tier": "standard", "capabilities": ["code", "tools", "review"], "contextTokens": 128000, "price": null, "billing": "metered", "trainsOnData": false, "source": "operator", "observed": "2027-01-01"},
    {"id": "example-provider/model-premium", "family": "example-premium-family", "tier": "premium", "capabilities": ["code", "tools", "review"], "contextTokens": 256000, "price": {"input": 1.11, "cachedInput": 0.11, "output": 4.11}, "billing": "metered", "trainsOnData": false, "source": "operator", "observed": "2027-01-01"},
    {"id": "example-provider/model-blocked", "family": "example-blocked-family", "tier": "economy", "capabilities": ["code", "tools", "review"], "contextTokens": 128000, "price": {"input": 0.01, "cachedInput": null, "output": 0.01}, "billing": "metered", "trainsOnData": false, "source": "operator", "observed": "2027-01-01"}
  ]
}
```
Provider, model and family names and prices above are invented examples.
## Fields
Top level: `version` is required and must be `1`; `models` is a required list; `policy` is an optional object. Unknown fields at any level refuse the file.
`policy.disabledFamilies` lists family slugs never selected unless a grant names them. If the key is present it replaces the built-in default entirely, so an empty list disables no family. `policy.roles` may only contain `implementer`, `corrector` and `reviewer`, each with only `capabilities` and `prefer`: a model must list every capability its role requires, and `prefer` orders model ids within a tier before cost is compared.
Each model:
- `id` (required): unique across the file, no whitespace.
- `family` (required): a slug of lowercase letters, digits, `_` or `-`, starting with a letter or digit, at most 64 characters; input is lowercased.
- `tier`: `economy`, `standard` or `premium`. Optional — see missing tiers below.
- `capabilities`: optional list of strings, default `[]`.
- `contextTokens` (required): a positive integer. It excludes a model only for a role whose policy sets a larger `minContextTokens`; the tokens reserved for an attempt are spending, not context.
- `price`: USD per million tokens, or `null`. An object must have both `input` and `output` keys; `cachedInput` is optional. Each value is a finite non-negative number or `null`. See null prices below.
- `billing`: `metered` (default) or `subscription`. A subscription model's estimated marginal cost is 0, whatever its price says.
- `trainsOnData`: must be explicitly `false`. `true`, `null` or omitting it all exclude the model, always.
- `source`: optional non-empty label, default `"operator"`.
- `observed`: optional non-empty label, stored as given; no date format is checked.
Selection starts at `economy` for routine/moderate classes and `standard` for complex/sensitive ones, and takes the cheapest suitable tier first; within a tier it uses the role's `prefer` order, then expected cost (a known cost ranks before an unknown one), then id.
## Null prices and missing tiers
A missing `tier` means `premium`: an unlabelled model is never assumed cheap, and a premium model is never selected without a grant naming its family.
`price: null`, or a `null` `input`/`output`, means the price is unknown — never zero. The estimate is then unknown and ranks behind known prices in its tier, but the model stays eligible. Two exceptions: when a USD cap applies, a metered model with an unknown price is excluded; and a grant-reliant model (premium or disabled family) with an unknown estimate is excluded when the grant sets a USD cap. The selection estimate is `needed_tokens * (0.8 * input + 0.2 * output) / 1,000,000`; `cachedInput` does not enter it, so a `null` `cachedInput` alone changes nothing.
## Enabling a premium or disabled family for one run
Neither a premium model nor a model in a disabled family is ever returned without a grant naming its family. Grant one for a single run (through the human gate, as every `decide` is):
```sh
brain dev decide RUN premium --families example-premium-family --max-tokens 100000 [--max-usd 5]
```
`--families` (comma-separated) and `--max-tokens` are required; `--max-usd` is optional and omitting it sets no USD cap in the grant. The grant excludes a model it would cover when the tokens needed exceed `maxTokens`, or the estimate exceeds `maxUsd`. When nothing qualifies only because of this gate, the refusal is `needs-premium-approval` rather than `no-model`.
## Checking the file
```sh
brain dev models          # add --json for machine-readable output
```
This validates the whole file and prints each model's id, family, tier, billing and prices (`unknown` for a `null` price). Fix the named field and re-run until it loads; only then will selection use it.
