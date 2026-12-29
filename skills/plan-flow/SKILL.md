---
name: plan-flow
description: Draw a multi-phase plan or rollout as an inline HTML flowchart. Use for visual progress reports with task dependencies, status, and T3 owner links here or in a side chat.
---

# Draw the plan in T3 Code

Use the bundled HTML renderer for a single snapshot. Keep execution, handoffs,
and thread state unchanged.

1. Identify the run. For a side chat, use `t3_thread_read` on the supplied
   coordinator with its environment ID. In the coordinator chat, use the
   conversation and its latest handoff. Use only paths tied to that run or
   supplied by the user. If you have no plan or path after checking the
   conversation or linked coordinator, ask for one and stop. Never search
   other checkouts or private session logs for a likely match.
2. Read the [plan](../multi-phase-plan/SKILL.md) and its existing
   [execution records](../orchestrate/STATE.md#checkpoint-progress).
   Include every unit, stack prerequisite, and decision gate. Use the recorded
   states, including `merge-ready`, and the latest gate resolutions. Keep
   unstarted work visible. Mark missing or conflicting evidence as unknown.
   Label the snapshot with the checkpoint time in the machine's local zone.
   For planning alone, label it "Plan only" and use `pending`.
3. Match the latest owner assignment in the handoff or coordinator's dispatch
   to T3 metadata. Use `t3_thread_list` with `includeSubagents` and page as
   needed. Take the exact URI from the matching thread's Markdown `link`.
   Check the environment and follow moves. A worker ID alone cannot establish
   a URI. Leave it out when uncertain. Avoid reading child results, which can
   acknowledge delivery.
4. Build the snapshot JSON from the supplied data. Keep each gate as its own
   node, separate from the tasks it blocks. Omit groups by default, so the
   chart shows every task at once. Add short group names from the plan's
   phases or workstreams only when the full graph is too large to follow,
   such as a plan with several dozen tasks, or when the user asks for a
   summary. Each group then collapses into one box. Give each task and gate a
   `purpose`, one short sentence that says what the task builds or what the
   gate decides, drawn from the plan's text for it. Each card shows its
   purpose under the title. Leave `purpose` out when the plan says no more
   than the title. Use this shape. Optional fields are `purpose`, `group`,
   `owner`, `thread`, `gate`, and `note`. A `note` holds status detail, such
   as a blocker or PR head, and shows when the reader opens the task. Supply
   `thread` only for a verified owner. Use "Unassigned" for known vacancies.

   ```json
   {
     "title": "Project search",
     "as_of": "Dec 28, 8:24 PM PST",
     "nodes": [
       {"id":"U1","title":"Query API","state":"done","needs":[],"owner":"Backend",
        "purpose":"Returns the top 50 matches for a query, with highlighted snippets."},
       {"id":"G1","title":"Result layout","state":"open","gate":true,"needs":[],
        "purpose":"Picks a grouped list by project or one ranked list."},
       {"id":"U2","title":"Results panel","state":"blocked","needs":["U1","G1"],"note":"Choose a layout.",
        "purpose":"Shows results under the search box as the user types."}
     ]
   }
   ```

5. Run the bundled renderer on this snapshot, even without T3 tools.
   In a private temporary directory, run
   `python3 "<skill directory>/scripts/render.py" snapshot.json > flow.html`.
   If writes are disabled, pipe the JSON to the same command with
   `/dev/stdin` as its input path and inspect stdout instead of redirecting.
   Check the task count, open gates, dependency paths,
   and owner destinations against the records. Use `html_preview` with the
   absolute output path. Inspect the graph at chat and phone widths.
   Show it inline with `html_render` and the chat preview's content height.
   If inline rendering is unavailable, link the standalone HTML file.
   If neither is possible, summarize the verified graph and name the limitation.
   Report missing evidence and unresolved owner links. If T3 blocks a link,
   give the matching task ID and T3's original Markdown link in chat.
