-- SR analysis pull, aggregated in the warehouse (Redshift, cashfree_warehouse_pg).
-- One row per hour x merchant x status x mode x PG x bank x card attrs x UPI handle x error x amount bucket.
-- ~7.5k rows for a 1.4M-transaction merchant-day (vs a truncated 1,048,575-row raw export).
--
-- Placeholders are filled by srlab/sources/metabase.py after strict validation:
--   {start}  inclusive timestamp 'YYYY-MM-DD HH:MM:SS'
--   {end}    exclusive timestamp 'YYYY-MM-DD HH:MM:SS'
--   {merchant_filter}  e.g. "AND merchantid IN (604088, 966649)" or ""
--   {mode_filter}      e.g. "AND paymentmode IN ('UPI', 'CREDIT_CARD')" or ""
-- Raw VPAs never leave the warehouse: only the handle after '@' is returned.
WITH t AS (
  SELECT id, merchantid, txtime, txstatus, paymentmode, amount, bankname, cardtype, cardcountry, pg, txmsg, paymentcode,
         CASE WHEN POSITION('@' IN cardnumber) > 0 THEN LOWER(SPLIT_PART(cardnumber, '@', 2)) END AS upi_handle
  FROM cfsellers.cftransactions
  WHERE txstatus != 'INIT_FAILED'
    AND txtime >= '{start}' AND txtime < '{end}'
    {merchant_filter}
    {mode_filter}
), e AS (
  SELECT CFE.transactionid, MIN(CFE.pgerrorcodeid) AS eid
  FROM cfsellers.cftransactionerrors CFE
  JOIN t ON CFE.transactionid = t.id
  GROUP BY 1
)
SELECT t.merchantid,
       DATE_TRUNC('hour', t.txtime) AS txtime,
       t.txstatus, t.paymentmode, t.pg, t.bankname, t.cardtype, t.cardcountry, t.upi_handle,
       PM.display,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN t.txmsg END AS txmsg,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN PEC.pgerrorcode END AS pgerrorcode,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN PEC.cferrordescription END AS cferrordescription,
       CASE WHEN t.amount <= 1000 THEN '0-1k' WHEN t.amount <= 10000 THEN '1k-10k'
            WHEN t.amount <= 50000 THEN '10k-50k' WHEN t.amount <= 100000 THEN '50k-1L'
            WHEN t.amount <= 200000 THEN '1L-2L' ELSE '>2L' END AS amount_category,
       COUNT(*) AS cnt,
       SUM(t.amount) AS amount
FROM t
LEFT JOIN e ON e.transactionid = t.id
LEFT JOIN cfsellers.pgerrorcodes PEC ON PEC.id = e.eid
LEFT JOIN cfsellers.paymentmodes PM ON PM.code = t.paymentcode
GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14
