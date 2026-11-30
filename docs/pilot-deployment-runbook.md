# Pilot deployment runbook

**Status:** active pilot runbook — update this document as the deployment changes.

This runbook deploys DockIt as a small, externally accessible EC2 pilot. It is
not a production high-availability design. Administrators use AWS Systems
Manager (SSM); pilot drivers use the CloudFront HTTPS URL and sign in through
Cognito. The FastAPI service is never directly public.

## Deployment shape

- One Amazon Linux 2023 x86_64 EC2 instance.
- A `t3.micro` instance is sufficient for smoke tests and a small pilot. Use
  standard CPU credits to avoid surplus-credit charges.
- One encrypted 20 GiB `gp3` EBS root volume. Do not attach EFS or FSx while
  SQLite remains the authoritative pilot store.
- FastAPI runs as the `dockit-api` systemd service on `127.0.0.1:8000`.
- Streamlit runs as the `dockit-ui` systemd service on `0.0.0.0:8501`, but its
  security group permits that port only from the pilot Application Load
  Balancer (ALB) security group.
- CloudFront provides the public HTTPS URL. Its distribution reaches the ALB
  over HTTP; the ALB is restricted to the AWS-managed CloudFront
  origin-facing prefix list and forwards to the Streamlit target group.
- Cognito Managed Login authenticates drivers using authorization code + PKCE.
  The Streamlit server exchanges the code and supplies the access token only to
  the private loopback API.
- SSM Session Manager supplies administrator shell access and optional private
  browser port forwarding. SSH remains closed in the security group.

## Cost and security guardrails

- Keep the instance, EBS, Cognito, and any later services within the AWS Free
  Tier or approved credits. Check the AWS console for current eligibility
  before creating a resource.
- This pilot deliberately uses CloudFront, an ALB, Secrets Manager, Cognito,
  managed Redis, and AgentCore. They incur charges outside some free-tier
  allowances; delete the distribution, ALB, cache, and AgentCore resources
  when the pilot finishes. Do not add a NAT Gateway, Elastic IP, EFS, or FSx
  without an explicit need and cost review.
- Use an EC2 instance profile with `AmazonSSMManagedInstanceCore`. Prefer SSM
  over SSH and do not store AWS keys, JWTs, database copies, or personal email
  addresses in this repository.
- Use Secrets Manager or a similarly approved secret store for every browser
  OAuth client secret, cookie secret, API key, or credential. Do not place
  them in a Git working tree, systemd unit, or terminal transcript.

## Backup and recovery

- The pilot EBS volume has the default EBS snapshot policy enabled with a
  daily schedule and three-day retention. This protects the host, SQLite pilot
  database, and deployed working tree from loss of the attached volume.
- The application also creates an on-volume SQLite backup before a deliberate
  pilot identity-data update. That backup helps reverse an operator mistake but
  is not a substitute for the EBS snapshots.
- A restore drill remains required before treating this as a releasable pilot:
  restore a snapshot to a new volume or instance, validate `/healthz` and
  `/readyz`, and confirm the intended pilot data is present.

## Observability and audit

- The CloudWatch agent runs on the pilot host. It publishes memory, root-disk,
  and swap utilisation every minute in the `DockIt/Pilot` metric namespace.
- It forwards only `dockit-api.service` and `dockit-ui.service` journal entries
  at `info` severity or above to the `/dockit/pilot/systemd` log group. The log
  group has a seven-day retention period; it does not collect unrelated host
  logs.
- The `DockItPilot` CloudWatch dashboard shows EC2 CPU plus the collected
  memory, root-disk, and swap metrics. It is an inspection aid, not an alerting
  mechanism.
- The EC2 role has a dedicated least-privilege policy that can read only the
  agent configuration parameter and publish the pilot metrics and log stream.
  The host does not hold static AWS credentials.
- No CloudWatch alarm actions or SNS notification subscriptions are configured
  yet, by pilot decision. Create them only after an alert destination and
  thresholds are selected.
- The multi-Region `dockit-pilot-audit` CloudTrail records read/write management
  events, includes global-service events, and validates delivered log files. It
  deliberately does not record billable data events for this small pilot.
- Its dedicated S3 destination blocks public access, enforces bucket-owner
  ownership and SSE-S3 encryption, and expires CloudTrail objects after 30
  days. It is not an application-data backup.

## Conversation services

- Driver conversation state runs on a private, TLS-encrypted ElastiCache
  Serverless Valkey cache. Its security group accepts only the application
  instance's security group on the cache ports; it has a one-GB storage limit,
  an ECPU limit, no snapshots, and no public endpoint.
- The application uses a dedicated Valkey RBAC user restricted to the hashed
  `dockit:conversation:*` key prefix. Its password is stored only in Secrets
  Manager and read through the EC2 instance role at application startup.
- AgentCore Harness provides model inference through a SigV4-only service
  boundary. The Harness has no tools or managed memory, uses a supported
  India-region text model through a tagged application inference profile, and
  enforces one iteration, 512 output tokens, and a 30-second timeout.
- The EC2 role can read only the Redis secret and invoke the named Harness and
  its managed runtime. It has no broad Bedrock or Secrets Manager permissions.
- The cluster-aware Redis and Secrets Manager wiring is deployed on the pilot
  host. Host-side and authenticated browser smoke tests verified the actual
  application AgentCore adapter, the `/api/v1/chat` route, and a multi-turn
  clarification. The Streamlit UI retains rendered chat turns only in its
  Streamlit session, scoped by token hash and thread ID; the history helper does
  not store a bearer token or chat transcript in source-controlled configuration.
- Chat admission resolves the authenticated driver's sole `IN_TRANSIT` trip at
  the server boundary. No active trip returns a friendly message without calling
  Redis or AgentCore. Every chat intent is bound to that server-owned shipment;
  the active shipment ID and status are rendered from source data rather than
  model prose.
- AgentCore uses isolated sessions for intent extraction and response
  composition. Redis remains the sole conversation-state store.
  Do not place a Redis password, cache endpoint, secret ARN, or Harness ARN in
  this runbook or source-controlled configuration.

## EC2 host preparation

1. Launch Amazon Linux 2023 x86_64 in the intended AWS Region.
2. Attach the EC2 role that grants `AmazonSSMManagedInstanceCore` and confirm
   Session Manager connectivity.
3. Install the runtime tools:

   ```bash
   sudo dnf upgrade -y
   sudo dnf install -y git python3.14 python3.14-pip sqlite
   ```

4. Add one GiB of swap on the pilot EBS volume. This prevents dependency
   installation or scheduler work from exhausting a `t3.micro` host:

   ```bash
   sudo fallocate -l 1G /swapfile
   sudo chmod 600 /swapfile
   sudo mkswap /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   sudo swapon -a
   ```

5. Clone the repository under `/opt/dockit/app`, create a Python 3.14 virtual
   environment, and install the application and pilot dependencies:

   ```bash
   sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755 /opt/dockit
   git clone <repository-url> /opt/dockit/app
   cd /opt/dockit/app
   python3.14 -m venv .venv
   source .venv/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -e '.[dev,ui]'
   pytest -q
   ruff check .
   mypy src
   ```

## Pilot database and local smoke test

The tracked schema seed creates a disposable pilot database. Do not use this
procedure for a production SetuHaul database without data-owner approval.

```bash
cd /opt/dockit/app
test ! -e data/dockit.db
sqlite3 data/dockit.db < data/setuhaul_schema_and_seed.sql
test ! -e .env
cp .env.example .env
```

For a first smoke test, start the API locally and verify:

```bash
nohup .venv/bin/dockit-api > /tmp/dockit-api.log 2>&1 &
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
curl -fsS http://127.0.0.1:8000/api/v1
```

## Persistent services

Create a non-login `dockit` system user, give it ownership of `/opt/dockit`,
and run both services through systemd. The service units use restart-on-failure
and systemd filesystem hardening. Keep the API loopback-only. The Streamlit
service may bind to all interfaces only when the instance security group allows
port 8501 solely from the ALB security group.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dockit-api dockit-ui
sudo systemctl status dockit-api dockit-ui --no-pager
```

Operational checks:

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
curl -fsSI http://127.0.0.1:8501
sudo journalctl -u dockit-api -n 80 --no-pager
sudo journalctl -u dockit-ui -n 80 --no-pager
```

The Streamlit module must have an executable module guard so `streamlit run`
actually invokes `run()`:

```python
if __name__ == "__main__":
    run()
```

Keep this change committed in the repository before future host updates.

## Public HTTPS delivery

The public delivery path is:

```text
Driver browser -- HTTPS --> CloudFront -- HTTP --> ALB -- HTTP:8501 --> Streamlit
                                                     |
                                                     +--> FastAPI on 127.0.0.1:8000
```

1. Create an internet-facing ALB in the instance VPC with a target group for
   port `8501`. Use `/_stcore/health` as the health check path and register the
   pilot instance.
2. Allow inbound port `8501` on the instance only from the ALB security group.
   Do not allow it from `0.0.0.0/0`.
3. Allow inbound port `80` on the ALB only from the AWS-managed CloudFront
   origin-facing prefix list. Do not open the ALB to arbitrary Internet
   clients.
4. Create a CloudFront distribution with the ALB as its custom origin, HTTPS
   redirect for viewers, a no-cache policy for the Streamlit application, and
   standard access logs in a private, lifecycle-managed S3 bucket.
5. Use an origin request policy that forwards the viewer `Host` header, query
   strings, and WebSocket-upgrade headers. Streamlit validates the browser
   origin and will reject WebSocket sessions if CloudFront substitutes the ALB
   hostname.
6. Keep the returned `cloudfront.net` hostname as deployment configuration,
   not source code. A custom domain requires a separate ACM certificate in
   `us-east-1` and a DNS change.

The CloudFront default hostname terminates browser TLS. The pilot ALB origin
uses HTTP because a default CloudFront hostname cannot be covered by an ALB
certificate. This is acceptable only for a short pilot with the ALB restricted
to CloudFront as above; use HTTPS on the ALB before a broader release.

### Public-delivery checks

```bash
sudo systemctl status dockit-api dockit-ui --no-pager
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
curl -fsS http://127.0.0.1:8501/_stcore/health
```

From a normal browser, open the CloudFront HTTPS hostname. It must render the
DockIt sign-in page without exposing an access-token text field. A blank page
or browser WebSocket `403` normally means the CloudFront origin request policy
is not forwarding the viewer host or the Streamlit CORS origin configuration is
wrong.

## Private browser access

Install the Session Manager plugin on the administrator workstation. A
user-directory installation is sufficient when administrator privileges are
unavailable. Authenticate the AWS CLI with a short-lived profile, then forward
the private Streamlit port:

```bash
aws ssm start-session \
  --profile <profile> \
  --region <region> \
  --target <instance-id> \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8501"],"localPortNumber":["8501"]}'
```

Keep that terminal open and browse to `http://127.0.0.1:8501`. This does not
need an inbound security-group rule.

## Pilot identity and browser sign-in

Pilot driver identity remains the server-side chain below. Cognito identifiers,
client secrets, cookie secrets, and individual email addresses are deployment
configuration and are kept outside this runbook.

1. A Cognito Lite User Pool in the deployment Region.
2. A confidential Cognito web app client with authorization-code OAuth,
   PKCE, `openid`, `email`, and `profile` scopes, the exact public
   `/oauth2callback` redirect URI, and the public logout URI.
3. A `drivers` Cognito group and approved pilot users.
4. A consented, real pilot email mapped to each selected source driver in the
   pilot database.
5. A controlled mapping from the immutable Cognito `sub` to the driver ID in
   `driver_identity_links`.

Use the local, administrator-only `dockit-enroll-driver` command for the final
mapping. It prompts for the approved email, resolves the associated driver,
enforces one subject and one driver per link, and appends an audit event. Run it
through SSM on the pilot host after the Cognito user's `sub` is known:

```bash
sudo -u dockit /opt/dockit/app/.venv/bin/dockit-enroll-driver --subject <cognito-sub>
```

It prints only the linked driver ID. Do not use direct `INSERT` statements for
`driver_identity_links`.

Do not use test-only `.test` addresses for a stakeholder who must receive an
invitation or complete email-based account recovery. Do not record email
addresses, access tokens, user-pool IDs, client IDs, instance IDs, account
numbers, secret ARNs, or database contents in this runbook.

The Streamlit OAuth settings are rendered on the host from a Secrets Manager
secret readable only by the EC2 instance role. The generated
`.streamlit/secrets.toml` must be owned by `dockit`, mode `0600`, ignored by
Git, and never copied to a workstation. Streamlit's identity cookie is used
only at the UI boundary. The API independently validates the Cognito access
token and performs driver-to-shipment ownership checks on every request.

### Verified authenticated pilot flow

One pilot driver completed the following API and UI flow. The public delivery
path was additionally verified through the Cognito Managed Login page; repeat
the complete browser sign-in after any Cognito, CloudFront, or Streamlit
configuration change:

1. Open the CloudFront HTTPS URL and choose **Sign in with SetuHaul**.
2. Complete Cognito Managed Login with the user's own permanent password.
3. Retrieve only that driver's current shipment.
4. Use the **Find feasible slots** card for that shipment.
5. Create a five-minute local hold for a selected option and cancel it before
   confirmation, verifying the `ACTIVE` to `RELEASED` transition.
6. Confirm a fresh hold, then repeat confirmation with the same UI-held
   idempotency key. The first response created one replacement appointment with
   `idempotent_replay: false`; the repeat returned that same appointment with
   `idempotent_replay: true`.
7. Use the **Report a delay** card through the Streamlit UI and verify the API
   returns the driver's updated declared ETA.

For administrator-created Cognito users, reset or set a permanent password
before direct `USER_PASSWORD_AUTH` testing. If the user pool uses email as a
sign-in identifier, verify the email for stakeholder use; use the exact Cognito
Username for administrative CLI diagnostics to avoid alias ambiguity.

## Next steps

1. Complete a public browser sign-in as each approved driver and verify that
   each sees only their own current `IN_TRANSIT` shipment.
2. Exercise the guided conversation policy: current-shipment details, report a
   delay, find feasible slots, release/confirm a hold, no-active-trip message,
   and an unrelated-question refusal. Raw delay or rescheduling prose should
   redirect the driver to a card rather than cause an automatic operational
   action.
3. Exercise API error/retry behaviour, including a deliberately expired login
   session and a request for a shipment the signed-in driver does not own.
4. Select a notification destination and alert thresholds before enabling
   CloudWatch/SNS alert actions.
5. Run and document an EBS restore drill, then add a tested deployment rollback
   procedure, an HTTPS ALB origin, and approved secret management before a
   broader release.
