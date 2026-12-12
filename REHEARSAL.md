# Demo run sheet (about 5 minutes)

Everything on screen that is simulated says SIMULATED: the shop, its ledger, the GSTR-2B and the
demo bills. Say so out loud once at the start. We prepare returns; we never file.

## 15 minutes before
1. `python scripts/smoke_deployed.py <API URL> --api-token .. --verify-token .. --app-secret .. --rehearsal`
   resets the demo data and checks every figure below. All PASS, or stop and read Render logs.
2. From the demo phone, send `hi` to the test number (opens WhatsApp's 24-hour reply window).
   Reply should be the help text. Do not send anything else, so the counts stay clean.
3. Dashboard open and signed in on the laptop, ITC tab ready. Phone screen mirrored.
4. Demo bills on the phone's gallery: `fixtures/bills/demo/01..04` (print them too, if a live
   photo looks better on stage).
5. Phone volume up for the Hindi voice note.

## On stage
| # | Do | Expect | Say |
|---|---|---|---|
| 1 | Send `01_clean.png` | "Received", then summary: Mysore Provision Stores, Rs 13,356, ✅ posted; Hindi voice note | Owner sends a photo, that's all. Code checks GSTIN and tax maths, not the AI. |
| 2 | Send `02_wrong_gstin.png` | ⚠️ sent to accountant: supplier GSTIN invalid (checksum mismatch) | A wrong GSTIN means lost credit. We catch it before it is booked. |
| 3 | Send `03_duplicate_sri_lakshmi.png` | 🔁 Duplicate, not posted again | Same bill sent twice is the most common mistake. |
| 4 | Send `04_total_wrong.png` | ⚠️ total mismatch: taxable + tax = Rs 3,150, bill says Rs 3,250 | |
| 5 | Dashboard → Review queue | bills 02 and 04 waiting; approve or reject one | Accountant stays in control. |
| 6 | Send `ITC` | ₹4,320 at risk: Kaveri 2,160, Ganesh 1,440, Nandini 720; ₹6,280 safe; Coastal Spices ₹90 not in books | The money number the owner cares about. |
| 7 | Send `NUDGE` | three forwardable supplier messages | One tap to chase the supplier. |
| 8 | Send `3B` | GSTR-3B for Nov: ₹6,920 to pay in cash; before 20 Dec the cost per day late, after it the fee + interest if filed today (on 30 Dec: ₹500 + ₹34.13) | Every rupee computed in code from rules.json. |
| 9 | Dashboard → ITC tab → Ask Munshi: "Kaveri ka kitna atka hai?" | ₹2,160; caption shows which agent answered | Lyzr agent, numbers guarded by code. |

Bills 01 to 04 are dated December 2026, so step 6 still shows Nov's ₹4,320 after step 1 posts.

## If something fails
- No reply in 30 s: switch to the backup screen recording and keep talking.
- Bill misread: say "this is exactly why it goes to the accountant's review queue", open the queue.
- After the run: dashboard sidebar → Rehearsal → Reset demo data (or re-run the smoke test with
  `--rehearsal`) before the next run.
