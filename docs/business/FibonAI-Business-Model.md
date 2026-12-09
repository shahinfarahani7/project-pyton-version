# FibonAI — Business Model

| Field | Value |
| --- | --- |
| **Document type** | Portable business explanation (decks, briefs, partner calls, onboarding, social content) |
| **Status** | **Proposed business model.** Engineering has not adopted it yet — see [§12](#12-conflicts-with-the-frozen-engineering-documents) |
| **Version** | 1.1 |
| **Date** | 2026-12-07 |
| **Primary source** | FibonAI White Paper (Persian, 21 pages: Abstract, Introduction, How FibonAI works, Economy, Governance, Disclaimer) |
| **Secondary source** | Product owner's corrected task flow (5 steps) and growth notes, 2026-11 |
| **Persian (فارسی)** | [FibonAI-Business-Model.fa.md](FibonAI-Business-Model.fa.md) |

> **Customer-facing rule:** FibonAI never shows prices to customers. Customers see **task credits** — how many credits they have left and how many credits a request will use.

> **Free offer:** new customers get their **first month free**, with free API access. There is no ongoing monthly free allowance. (The white paper describes a monthly free quota; the product owner replaced it with the first-month offer on 2026-12-07.) No euro, dollar or token price appears on the website, in the portal, or in marketing.

---

## 1. One-paragraph pitch

FibonAI is a **decentralized AI execution network**. It turns the idle compute of ordinary people's phones and tablets into coordinated capacity for running real AI tasks for customers. Every task is sent to **at least three phones**; the platform compares their answers, returns the result they agree on, and rewards the phones that got it right with **FibonAI tokens**. FibonAI itself does not process tasks and does **not keep a central database of customers' confidential data**.

---

## 2. The problem and the opportunity

- **Demand for AI is growing faster than centralized infrastructure can serve it affordably.** Running every model on central servers is expensive for many teams.
- **Millions of phones and PCs sit idle** most of the day, with CPUs, GPUs, NPUs, memory and storage unused.
- **Data stays concentrated** in a few large companies that store it centrally and can resell or misuse it.

The real opportunity is not "use spare devices". It is a **controlled platform** that knows which device is suitable, protects both the user and the request, and produces a result that can be **measured and validated**. The hard part is orchestration: devices differ in memory, heat, connectivity, model support, battery and speed. They disconnect, fail, and may return incomplete or invalid output.

---

## 3. Who takes part

| Participant | Role | What they get |
| --- | --- | --- |
| **Requester (customer)** | Individuals and businesses who send AI tasks | First month free; validated results; privacy by design |
| **Worker (participant device)** | Phone or tablet owners who opt in | FibonAI tokens for every correct task |
| **FibonAI Core** | The coordinating platform | Assesses, dispatches and validates — never executes tasks itself |
| **Treasury** | Community-governed reserve | 25% of every reward release (see §7) |
| **Token holders** | Holders above a set threshold | Vote on treasury use and protocol proposals |
| **Parent investment company** | Founders: software engineers, developers, industrial engineers, finance and economics specialists | Allocation released yearly on the same schedule as workers |
| **Developers** | Build and maintain the protocol and apps | Part of the stakeholder set named in the white paper |

**Minimum worker device:** a smartphone with **4 GB RAM** and **4 GB free storage**. That low bar is deliberate: anyone can join, from anywhere, with a device they already own. No one has a monopoly on participation.

---

## 4. What customers can ask for

FibonAI serves both **private (business)** and **public (everyday)** requesters. Customers pick from a list of tasks the network can run. These are aimed at everyday needs, for example:

- Reading and extracting text from documents and receipts (OCR)
- Summarizing, classifying or translating text
- Helping draft an article
- Editing or checking a photo or video (e.g. background removal, quality checks)

Each request produces **one independent output**. FibonAI is **not a chatbot** and keeps no conversation memory; a new task needs a new request.

---

## 5. How one task works (the five-step flow)

```mermaid
sequenceDiagram
    participant R as Requester
    participant C as FibonAI Core
    participant W as 3+ Worker phones
    participant T as Treasury

    R->>C: 1. Send a task (uses free or token-backed credit)
    C->>C: 2. Quick assessment: safety check,<br/>difficulty class K, expected time
    C->>W: 3. Queue and dispatch to at least 3 eligible phones
    W->>W: 4. Each phone runs the task on-device
    W->>C: Results
    C->>C: 5. Consensus: compare results
    C->>W: Tokens to the phones that agreed
    C->>T: Treasury share
    C->>R: The validated result
```

1. **Credit.** New requesters get their **first month free**. After that, they get **monthly credit for more (or unlimited) requests** with FibonAI tokens, through a FibonAI account subscription.
2. **Quick assessment.** When a request arrives, FibonAI makes a fast, brief initial estimate of its **difficulty and time**. This is not for storing data. It is used to find the **most suitable workers** and to confirm the request passes **non-malicious checks**.
3. **Dispatch.** After assessment, the task joins the queue and is sent **as soon as possible** to **at least 3 eligible worker phones** with an explicit task contract.
4. **Processing.** The phones process the request and send their answers back. Phones that return a **correct** answer receive **FibonAI tokens**.
5. **Validation and delivery.** FibonAI Core compares the answers by **consensus**. When the consensus rules are met, the agreed answer is returned to the requester as the validated result. A task is never "completed" just because a worker says so; it is complete only when the control plane accepts a result that passed the validation policy.

---

## 6. Workers: joining and staying honest

**Joining.** Each device registers and gets an identity linked to an authenticated user. It reports what it can do: platform, runtime version, usable memory, execution backends, storage and installed models. A renewable **session** with heartbeats shows it is online; missed heartbeats remove it from scheduling. A short **lease** stops a disconnected worker from holding a task forever.

**Capability-based scheduling.** Tasks go to devices that meet the task's needs — platform, model/runtime compatibility, memory, storage and current availability — not simply to whoever arrived first. Eligible workers are ranked by availability, recent reliability, latency and current workload.

**Honesty.** Workers that try to cheat or are lazy (stall consensus, return junk) get a **warning**. If it repeats, they are **removed from participation automatically**, with no manual intervention.

---

## 7. Rewards: how tokens are shared per task

Each time a task is dispatched, an amount **X** of tokens is released for it. How X is shared depends on how many workers agree:

| Round | Workers so far | Workers who agree | Each agreeing worker gets | Total to workers | To treasury |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | 3 | 25% of X | 75% | 25% |
| 1 | 3 | 2 | 25% of X | 50% | 50% |
| 2 (no agreement in round 1: +2 new workers) | 5 | 3 | 25% of X | 75% | 25% |
| 3 (+2 new) | 7 | 4 | 18.75% of X | 75% | 25% |
| 4 (+2 new) | 9 | 5 | 15% of X | 75% | 25% |

- If **no two workers agree**, the validator keeps the answers and sends the task to **2 new workers**, repeating up to **10 rounds**.
- In extended rounds, **75% of X is split equally among the agreeing workers** and 25% goes to the treasury.
- If there is still no consensus after 10 rounds, the task is **returned without a result**.
- Only workers whose answer matches the consensus are rewarded.

### Difficulty multiplier

A task can count as several **base tasks** depending on difficulty:

\[ T = K \times T_{base} \]

If the quick assessment places a task in **difficulty class 3**, the requester's credit (free or purchased) is charged **3 × base task**, and the tokens released for workers and treasury are also **3 × the base amount**. Customers see this as credits used, never as a price.

---

## 8. Token economy

| Element | Rule (white paper) |
| --- | --- |
| **Total supply** | **21 billion** FibonAI tokens — fixed |
| **Inflation** | Anti-inflationary: **no new tokens are ever minted** |
| **Participant (worker) pool** | **16 B**, released over time by the **Infinite Fibonacci Power Emission Model (IFPEM)** — a geometric Fibonacci power schedule with exponent 0.25 over n years and an infinite horizon. Year 1 release is about **1.88 B** |
| **Parent investment company & token holders** | **5 B** (≈ 23.8% of supply), released **yearly on the same IFPEM schedule** as the worker pool |
| **Private investors** | Can buy only the tokens released **that year**. Future years' tokens can be pre-bought only through **forward contracts** that mature in those years. This keeps selling pressure from unlocks low and steadily decreasing |
| **Treasury inflow** | 25% of every reward release, plus any yearly worker emission **not used** |
| **Treasury use** | Decided by governance: **burn**, fund **development**, or support the economy through **staking/deposits** |

**Worked example (year 1).** About 1.88 B worker tokens are scheduled.
- If only 1.6 B are earned: the treasury gets 25% of 1.6 B (400 M) **plus** the unused 0.28 B (280 M), so **680 M** in total.
- If demand exceeds the plan **and** governance approves: the treasury can release from its yearly share (e.g. 25% of 1.88 B = 470 M) back into rewards. Of that, 75% goes to workers and 25% stays in the treasury. Re-using that remaining 25% needs a new governance vote.

**After the subsidy pool.** When the subsidized worker tokens run out, worker rewards are funded by **requester subscriptions**. After their free first month, requesters obtain FibonAI tokens through the **decentralized or centralized exchanges** where the token is listed.

---

## 9. Governance

- **Technical governance:** bug fixes, parameter changes and major technology upgrades. Upgrades must be smooth, and participants must accept them as legitimate, because millions of independent devices must update.
- **Resource governance:** above all, the **treasury**, governed by token holders above a set threshold. They can propose and vote to burn treasury tokens, use them for development, or add them to that year's worker rewards.
- **How decisions are made:** some **off-chain** (discussion at events and general assemblies), some **on-chain** (online voting by holders; more transparent, but scenarios must be precise). Critical cases can combine both.

---

## 10. Privacy and trust

- **No central store of confidential data.** FibonAI does not keep customer data. Each task payload carries **only the minimum data** needed to run it.
- **Least privilege.** Workers never get control-plane credentials. Requesters never address worker devices directly. Authentication and authorization are enforced at the gateway and service boundaries.
- **Integrity.** Model artifacts carry **integrity checks**, and data in transit is **encrypted**.
- **Five design principles:** device-aware execution, an explicit contract for every task, verifiable results, privacy-aware data handling, and operational transparency.

---

## 11. Growth and messaging

### 11.1 Customer acquisition

- **Launch offer:** **1 month free with a free API** for new customers, so they bring real projects to share with workers.
- **After the first month:** customers continue with monthly credit. There is no ongoing free allowance.

### 11.2 Keeping the cycle going

Tokens are **not a one-time payout**. The goal is that participants keep going:

- Workers keep their phones contributing and keep earning tokens for correct work.
- Requesters use tokens for monthly credit, so value circulates inside the network.
- Everyone is encouraged to **invite others** — new requesters bring tasks, new workers bring capacity — so the network grows and keeps running.

### 11.3 Say / don't say

| Say | Don't say |
| --- | --- |
| "Your first month is free, API included" | Any price in €, $ or tokens per task; "free every month" or "free forever" |
| "Earn FibonAI tokens for correct tasks" | "Guaranteed income", "passive income", "get rich" |
| "Tokens keep the network going — invite others and keep the cycle running" | "Investment", "returns", "the token will go up", "APY" |
| "Fixed supply of 21 B; no new tokens are ever minted" (factual) | Predictions of token value or liquidity |
| "Your phone works only while you opt in" | "Mining" or hidden background compute |
| "Results are checked by at least 3 phones" | "100% accurate" |

### 11.4 Required disclaimer (short form)

> Nothing here is legal, financial, business or tax advice. FibonAI tokens have no guaranteed value or liquidity, are not refundable, and are not money, e-money, securities, debt, fund units or an investment or speculative product. Holding them gives no rights to revenue, profit, shares, ownership or dividends. Participation, whether buying tokens or connecting a device as a worker, is your own choice and responsibility. Tokens may be restricted or unavailable where they would count as a security or financial product. The English version of the white paper prevails over translations.

---

## 12. Conflicts with the frozen engineering documents

This model is the **business direction**. The repository's **frozen** engineering sources still describe the first commercial release (GA1) differently. Engineering must not adopt this model until a **v3 architecture revision and legal sign-off** change those sources.

| Topic | This business model | Frozen sources today ([canonical-decisions.yaml](../../production/canonical-decisions.yaml), [EDGE-MINT-TARGET-ARCHITECTURE-v2.md](../EDGE-MINT-TARGET-ARCHITECTURE-v2.md), [docs/01-business/](../01-business/)) |
| --- | --- | --- |
| Customer pricing | No prices shown; first month free, then token-backed monthly credit | Fixed EUR quote shown before every task |
| Worker reward | FibonAI tokens, consensus split (§7) | EUR "reward micros" via Stripe Connect; tokens disabled in GA1 |
| Token | Core of the economy (21 B fixed supply) | `token: disabled` for GA1; no public token sale |
| Redundancy | At least 3 workers per task by default | One worker per task by default; consensus is an optional verification tier |
| Exchanges | Requesters obtain tokens on DEX/CEX | Out of scope for GA1 |

**What already matches:** the server is the only scheduler; capability-based scheduling; heartbeat sessions and short leases; no worker accept/reject per task; untrusted worker results with validation before completion; minimal payloads; least privilege; signed, integrity-checked models; no mining language.

**Open items for the product owner:**

1. The architecture v3 revision covering token rewards, default 3-worker consensus and token-backed customer credit.
2. Legal review of token issuance, exchange listing and investor forward contracts, per jurisdiction.
3. The limits of the free first month (number of base tasks, included task types, API rate limits). The current portal code still grants a monthly free FIBON credit and must be changed to match.
4. The base-task token amount X and the difficulty classes K.
5. Whether the customer portal hides internal pricing as well as the marketing site.

---

## 13. Document history

| Version | Date | Change |
| --- | --- | --- |
| 1.0 | 2026-11-17 | First version from the white paper and the product owner's corrected flow |
| 1.1 | 2026-12-07 | Free offer is the first month only; no ongoing monthly free allowance |
