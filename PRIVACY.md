# Munshi AI: privacy policy

Munshi AI is a student prototype built for the Tech4Bharat hackathon. It is a bookkeeping assistant
for small shops on WhatsApp. This policy covers the demo service run by the team.

## What we collect
- **Your WhatsApp number and messages you send to Munshi**: to reply to you.
- **Bill photos you send**: to read the bill (supplier, GSTIN, invoice number, amounts, tax).
- **Ledger entries and review notes** made from those bills, and an audit log of actions.

## How we use it
- Bill photos are sent to Google Gemini to read the text. Questions about GST credit may be sent to
  Lyzr Agent Studio or Google Gemini to draft a reply. Voice replies, if on, use Sarvam AI.
- Figures are computed by Munshi's own code. Munshi prepares books and drafts; it never files returns,
  makes payments or contacts your suppliers on its own.
- We do not sell or share your data with anyone else, and we do not use it for advertising.

## Storage and deletion
- Data is stored on the demo server and, when configured, in a Supabase database (Mumbai region).
- The demo data may be reset at any time. To have your data deleted, message the team through the
  contact on the project's GitHub page, and we will remove it.

## Demo data
Figures shown in the demo (suppliers, GSTR-2B, sales) are simulated and labelled SIMULATED.

Last updated: 13 December 2026.
