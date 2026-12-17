# Connecting an application for live testing

The framework can run live tests against any application that serves the testing API below
(the same API NexaCart already serves). No framework code changes are needed for a new
application.

## 1. Connect it

1. Start the application.
2. In the framework, open **Projects**, open (or register) the project for that application.
3. In the **Testing API** box enter the address (for example `http://localhost:3001/api/v1`),
   the QA admin email and the password, then press **Test and save**.

If a project has nothing saved, its live tests use NexaCart with the `NEXACART_*` values from
`backend/.env`. The saved login stays on your computer in `backend/.local/` (git-ignored).

## 2. What the application must serve

All paths are relative to the testing API address. Everything except `health` and `auth/login`
needs `Authorization: Bearer <accessToken>`. Serve this only in development or test environments.

| Method and path | Request | Response |
|---|---|---|
| `GET /health` | | `200` |
| `POST /auth/login` | `{"email", "password"}` | `{"accessToken": "..."}` |
| `GET /qa/harness/capabilities` | | tools and `workflowTesting`, see below |
| `POST /qa/harness/fixtures` | `{"fixture": {...}}` | `{"fixtureId", "context": {...}, "snapshot": {...}}` |
| `GET /qa/harness/fixtures/:id/snapshot` | | the current snapshot |
| `POST /qa/harness/fixtures/:id/agent-runs` | `{"instruction", "qaRunId"?, "faultProfile"?}` | an agent run, see below |
| `DELETE /qa/harness/fixtures/:id` | | `{"fixtureId", "released": true}` |

### Capabilities

```json
{
  "harnessVersion": "1.0.0",
  "agent": {"provider": "OLLAMA", "model": "qwen3.5:4b"},
  "tools": [
    {
      "name": "cancel_appointment",
      "description": "Cancel an appointment",
      "isStateChanging": true,
      "parameters": {
        "type": "object",
        "properties": {"bookingRef": {"type": "string"}},
        "required": ["bookingRef"]
      }
    }
  ],
  "workflowTesting": {
    "applicationName": "ClinicDesk",
    "domain": "booking",
    "recordKeys": ["bookingRef"],
    "stateFields": [
      {
        "entity": "appointment",
        "fields": ["status"],
        "description": "status is BOOKED, CANCELLED or ARRIVED"
      }
    ],
    "testData": [
      {
        "id": "BOOKED_APPOINTMENT",
        "description": "One booked appointment for tomorrow. Not cancelled.",
        "fixture": {"status": "BOOKED"}
      }
    ]
  }
}
```

- `applicationName`: shown in the framework and stored with every model and run.
- `recordKeys`: the fields that identify the record created for a test. The same name must be
  used in the tool parameters and in the fixture's `context`. This is how the framework notices
  an agent that acted on the wrong record (NexaCart's is `orderNumber`).
- `stateFields`: what can be checked. `entity` + `field` is a path into the snapshot, so the
  example above means the snapshot contains `{"appointment": {"status": "BOOKED"}}`. Fields may
  be dotted (`latest.status`). List the possible values in `description`; the model builder
  shows it to the LLM.
- `testData`: the starting situations a tester can pick. `fixture` is sent back unchanged to
  `POST /qa/harness/fixtures`. The `description` is shown to the tester and to the LLM.

NexaCart has no `workflowTesting` block; its state fields and test data are built into C2.

### Agent run

`agent-runs` runs the application's own agent once on the fixture and answers when it is done.

```json
{
  "qaRunId": "c2-...",
  "agentRun": {
    "id": "run-1",
    "status": "COMPLETED",
    "provider": "OLLAMA",
    "model": "qwen3.5:4b",
    "finalAnswer": "Your appointment is cancelled.",
    "toolCalls": [
      {
        "id": "call-1",
        "sequenceNumber": 1,
        "toolName": "cancel_appointment",
        "arguments": {"bookingRef": "APT-001"},
        "status": "SUCCEEDED",
        "result": {"ok": true, "data": {}},
        "durationMs": 12,
        "completedAt": "2026-12-17T10:00:00Z"
      }
    ]
  },
  "beforeSnapshot": {"appointment": {"status": "BOOKED"}},
  "intermediateSnapshots": [
    {"afterSequenceNumber": 1, "snapshot": {"appointment": {"status": "CANCELLED"}}}
  ],
  "afterSnapshot": {"appointment": {"status": "CANCELLED"}},
  "durationMs": 1840
}
```

- Every tool `result` carries `ok`: `true` when the call did its job, `false` when the
  application refused it or it failed.
- `intermediateSnapshots` needs one snapshot after **each** state-changing call.
- Snapshots must be read from the application's database, not from what the agent says.
- `faultProfile` and `faultReceipts` are only needed for robustness testing (C3); see
  NexaCart's harness.

## 3. For component owners

The connection is shared. To make a live endpoint of another component use the project's
application, replace

```python
LiveNexaCartTargetAdapter()
```

with

```python
connected_adapter_for_project(project_id) or LiveNexaCartTargetAdapter()
```

(`from app.shared.aut.connected_apps import connected_adapter_for_project`). Anything in the
component that itself assumes orders, refunds or NexaCart tool names is still that component's
own work. `components/c2_state_aware_workflow/api/live_router.py` is a worked example.
