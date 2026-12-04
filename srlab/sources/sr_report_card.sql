-- Metabase question 23625 "SR REPORT DATA" (db 45, Redshift). Download the result as CSV and upload it to the SR report app.
-- Aggregated: one row per day x status x mode x PG x bank x card attrs x UPI app/flow/remitter bank x error x amount band, with cnt.
-- row_type = 'MERCHANT' rows are the selected MIDs. row_type = 'MCC_PEERS' rows are all OTHER merchants with the same MCC
-- (same dates and modes, daily grain), used for the "MCC Avg SR" sheet.
-- INIT_FAILED is excluded everywhere. Raw VPAs / card numbers never leave the warehouse.
WITH t AS (
  SELECT id, merchantid, txtime, txstatus, paymentmode, amount, bankname, cardtype, cardcountry, pg, txmsg, paymentcode
  FROM cfsellers.cftransactions
  WHERE txstatus != 'INIT_FAILED'
    [[AND {{merchantid}}]]
    [[AND txtime >= {{start_date}}]]
    [[AND txtime < DATEADD(day, 1, {{end_date}})]]
    [[AND {{paymentmode}}]]
),
e AS (
  SELECT CFE.transactionid, MIN(CFE.pgerrorcodeid) AS eid
  FROM cfsellers.cftransactionerrors CFE JOIN t ON CFE.transactionid = t.id
  WHERE 1 = 1
    [[AND CFE.txtime >= {{start_date}}]]
    [[AND CFE.txtime < DATEADD(day, 1, {{end_date}})]]
  GROUP BY 1
),
u AS (
  SELECT m.transactionid,
         NULLIF(UPPER(JSON_EXTRACT_PATH_TEXT(m.value, 'psp')), '') AS upi_app,
         NULLIF(UPPER(JSON_EXTRACT_PATH_TEXT(m.value, 'remitterBank')), '') AS remitter_bank
  FROM cfsellers.transactionmetadata m JOIN t ON m.transactionid = t.id
  WHERE m.keyid = 3 AND t.paymentmode LIKE '%UPI%'
    -- date filter on addedon lets Redshift skip old blocks (10x faster); addedon = txtime + 0-1 min
    [[AND m.addedon >= {{start_date}}]]
    [[AND m.addedon < DATEADD(hour, 25, {{end_date}})]]
),
mids AS (SELECT DISTINCT merchantid FROM t),
mcc AS (
  SELECT r.merchantid, MAX(r.regval) AS mcc
  FROM cfsellers.merchantregdetails r JOIN mids ON mids.merchantid = r.merchantid
  WHERE r.regkey = 'mcc' GROUP BY 1
),
peers AS (
  SELECT r.merchantid, MAX(r.regval) AS mcc
  FROM cfsellers.merchantregdetails r
  WHERE r.regkey = 'mcc' AND r.regval IN (SELECT mcc FROM mcc) AND r.merchantid NOT IN (SELECT merchantid FROM mids)
  GROUP BY 1
)
SELECT 'MERCHANT' AS row_type, t.merchantid, mcc.mcc,
       DATE_TRUNC('day', t.txtime) AS txtime,
       t.txstatus, t.paymentmode, PM.display, t.pg,
       CASE WHEN t.paymentmode LIKE '%UPI%' THEN NULL ELSE t.bankname END AS bankname,
       t.cardtype, t.cardcountry,
       -- UPI flow from bankname: blank = collect, 'qrcode' / 'podQrCode' = QR, 'link' (and anything else) = intent
       CASE WHEN t.paymentmode LIKE '%UPI%' THEN CASE WHEN NULLIF(t.bankname, '') IS NULL THEN 'COLLECT'
            WHEN LOWER(t.bankname) LIKE '%qr%' THEN 'QR' ELSE 'INTENT' END END AS upi_flow,
       u.upi_app, u.remitter_bank,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN t.txmsg END AS txmsg,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN PEC.pgerrorcode END AS pgerrorcode,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN PEC.cferrordescription END AS cferrordescription,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN PEC.source END AS error_source,
       CASE WHEN t.txstatus <> 'SUCCESS' THEN PEC.reason END AS error_reason,
       CASE WHEN t.amount <= 1000 THEN '0-1k' WHEN t.amount <= 10000 THEN '1k-10k'
            WHEN t.amount <= 50000 THEN '10k-50k' WHEN t.amount <= 100000 THEN '50k-1L'
            WHEN t.amount <= 200000 THEN '1L-2L' ELSE '>2L' END AS amount_category,
       COUNT(*) AS cnt, SUM(t.amount) AS amount
FROM t
LEFT JOIN e ON e.transactionid = t.id
LEFT JOIN cfsellers.pgerrorcodes PEC ON PEC.id = e.eid
LEFT JOIN u ON u.transactionid = t.id
LEFT JOIN mcc ON mcc.merchantid = t.merchantid
LEFT JOIN cfsellers.paymentmodes PM ON PM.code = t.paymentcode
GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20

UNION ALL

SELECT 'MCC_PEERS', NULL, peers.mcc,
       DATE_TRUNC('day', txtime), txstatus, paymentmode, NULL, pg, NULL, cardtype, cardcountry,
       CASE WHEN paymentmode LIKE '%UPI%' THEN CASE WHEN NULLIF(bankname, '') IS NULL THEN 'COLLECT'
            WHEN LOWER(bankname) LIKE '%qr%' THEN 'QR' ELSE 'INTENT' END END,
       NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
       COUNT(*), SUM(amount)
FROM cfsellers.cftransactions JOIN peers ON peers.merchantid = cfsellers.cftransactions.merchantid
WHERE txstatus != 'INIT_FAILED'
  -- IN (subquery) first lets Redshift filter the big table before the join (about 9x faster than a plain join)
  AND cfsellers.cftransactions.merchantid IN (SELECT merchantid FROM peers)
  [[AND txtime >= {{start_date}}]]
  [[AND txtime < DATEADD(day, 1, {{end_date}})]]
  [[AND {{paymentmode}}]]
GROUP BY 3,4,5,6,8,10,11,12
