# EasyProxy local development efficiency

Preserve the repository's actual contracts, security/proxy boundaries, and documented release tests. This file adds local workflow guidance only.

- Select the owning component first: `tools/easyproxyctl`, `service/base`, `upstreams/aggregator`, `upstreams/misub`, or `service/base/frontend`. Batch direct file reads and edits; reuse existing lockfiles, dependencies and Go build cache.
- During the inner loop run the affected Go package tests (`go test ./...` from the owning Go module, or narrower verified package/test selection), Python target tests, or frontend/misub focused test/type/lint commands as appropriate. Use `-count=1` when proving fresh execution or when existing gates require it. Do not rebuild unrelated containers or native release packages after routine component edits.
- Run the documented all-component checks, image/package/version and deployment gates when required by the change or release. Do not alter proxy filtering, account policies, endpoint access, security tests or production settings to reduce development time. Avoid unnecessary network calls and never expose credentials in logs.
- Report the exact completed checks, remaining integration risks and whether a real service/image test was performed; stop when scoped acceptance and mandatory gates pass.
