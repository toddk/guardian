#!/usr/bin/env bash
# One-time owner action. Creates an additive ruleset, never replaces existing protections.
set -euo pipefail
repo="${1:?Usage: scripts/configure-github.sh owner/repo}"
[[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || exit 2
api="repos/$repo"
test "$(gh api "$api" --jq '.default_branch')" = main
test "$(gh api "$api" --jq '.permissions.admin')" = true
gh api "$api/contents/uv.lock?ref=main" --silent
gh api "$api/contents/.github/workflows/ci.yml?ref=main" --silent
gh api -X PUT "$api/vulnerability-alerts" --silent
gh api -X PUT "$api/automated-security-fixes" --silent
gh api -X PATCH "$api" -F allow_squash_merge=true --silent

# Require a PR and a green, current GitHub Actions check. No bypass actors.
rules=$(gh api --paginate "$api/rulesets" --jq '.[] | select(.name == "Guardian main") | .id')
if [[ -n "$rules" ]]; then
  echo 'Guardian main ruleset already exists. Review it before enabling repository variables.'
  exit 1
fi
gh api -X POST "$api/rulesets" --input - --silent <<'JSON'
{
  "name":"Guardian main", "target":"branch", "enforcement":"active",
  "conditions":{"ref_name":{"include":["refs/heads/main"],"exclude":[]}},
  "rules":[
    {"type":"deletion"},
    {"type":"non_fast_forward"},
    {"type":"pull_request","parameters":{
      "required_approving_review_count":0,"dismiss_stale_reviews_on_push":true,
      "require_code_owner_review":false,"require_last_push_approval":false,
      "required_review_thread_resolution":true
    }},
    {"type":"required_status_checks","parameters":{
      "required_status_checks":[{"context":"observer","integration_id":15368}],
      "strict_required_status_checks_policy":true
    }}
  ]
}
JSON
echo "Review https://github.com/$repo/settings/rules before enabling releases and merges."
