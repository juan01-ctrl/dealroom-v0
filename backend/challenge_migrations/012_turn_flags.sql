-- What a turn that keeps the offer told the brand: an offer restated and waiting for a yes,
-- a question noted for the creator, the notice about who approves. Such a turn writes no deal
-- sheet, so these travel with its job and are laid over the sheet they extend when the next
-- turn starts. Shape: {"sheet_id": <challenge_deal_sheet.id>, "flags": {...}}.
ALTER TABLE challenge_job ADD COLUMN turn_flags jsonb;
