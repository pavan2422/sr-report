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

-- One scan, four peer summaries (GROUPING SETS): daily view, card issuer / bank, amount band,
-- and one row per peer merchant without its MID (cnt = attempts, amount = successes) for the peer count and rank.
SELECT CASE WHEN GROUPING(d) = 0 THEN 'MCC_PEERS' WHEN GROUPING(bank) = 0 THEN 'MCC_PEERS_BANK'
            WHEN GROUPING(mid) = 0 THEN 'MCC_PEERS_MID' ELSE 'MCC_PEERS_AMT' END,
       NULL, mcc, d, txstatus, paymentmode, NULL, pg, bank, cardtype, cardcountry, flow,
       NULL, NULL, NULL, NULL, NULL, NULL, NULL, amt_band, COUNT(*),
       CASE WHEN GROUPING(mid) = 0 THEN SUM(CASE WHEN txstatus = 'SUCCESS' THEN 1 ELSE 0 END) ELSE SUM(amount) END
FROM (
  SELECT peers.mcc, peers.merchantid AS mid, DATE_TRUNC('day', txtime) AS d, txstatus, paymentmode, pg, cardtype, cardcountry, amount,
         CASE WHEN paymentmode LIKE '%UPI%' THEN CASE WHEN NULLIF(bankname, '') IS NULL THEN 'COLLECT'
              WHEN LOWER(bankname) LIKE '%qr%' THEN 'QR' ELSE 'INTENT' END END AS flow,
         CASE WHEN paymentmode NOT LIKE '%UPI%' THEN bankname END AS bank,
         CASE WHEN amount <= 1000 THEN '0-1k' WHEN amount <= 10000 THEN '1k-10k'
              WHEN amount <= 50000 THEN '10k-50k' WHEN amount <= 100000 THEN '50k-1L'
              WHEN amount <= 200000 THEN '1L-2L' ELSE '>2L' END AS amt_band
  FROM cfsellers.cftransactions JOIN peers ON peers.merchantid = cfsellers.cftransactions.merchantid
  WHERE txstatus != 'INIT_FAILED'
    -- IN (subquery) first lets Redshift filter the big table before the join (about 9x faster than a plain join)
    AND cfsellers.cftransactions.merchantid IN (SELECT merchantid FROM peers)
    [[AND txtime >= {{start_date}}]]
    [[AND txtime < DATEADD(day, 1, {{end_date}})]]
    [[AND {{paymentmode}}]]
) x
GROUP BY GROUPING SETS (
  (mcc, d, txstatus, paymentmode, pg, cardtype, cardcountry, flow),
  (mcc, txstatus, paymentmode, bank),
  (mcc, txstatus, paymentmode, amt_band),
  (mcc, paymentmode, mid))
HAVING GROUPING(mid) = 1 OR COUNT(*) >= 200

UNION ALL

-- UPI failure messages of the peers. Reading txmsg is the slow part, so this covers only the last 10 days of the range
-- (txtime = first day covered). SUCCESS rows are included, so the rates are worked out within the same days.
SELECT 'MCC_PEERS_FAIL', NULL, peers.mcc, MIN(DATE_TRUNC('day', txtime)), txstatus, paymentmode, NULL, pg, NULL, NULL, NULL,
       CASE WHEN NULLIF(bankname, '') IS NULL THEN 'COLLECT' WHEN LOWER(bankname) LIKE '%qr%' THEN 'QR' ELSE 'INTENT' END,
       NULL, NULL, CASE WHEN txstatus <> 'SUCCESS' THEN LEFT(UPPER(txmsg), 90) END, NULL, NULL, NULL, NULL, NULL,
       COUNT(*), SUM(amount)
FROM cfsellers.cftransactions JOIN peers ON peers.merchantid = cfsellers.cftransactions.merchantid
WHERE txstatus != 'INIT_FAILED' AND paymentmode LIKE '%UPI%'
  AND cfsellers.cftransactions.merchantid IN (SELECT merchantid FROM peers)
  [[AND txtime >= {{start_date}}]]
  [[AND txtime >= DATEADD(day, -9, {{end_date}})]]
  [[AND txtime < DATEADD(day, 1, {{end_date}})]]
  [[AND {{paymentmode}}]]
GROUP BY 3, 5, 6, 8, 12, 15
