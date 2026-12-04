-- Question 23625 before 2026-12-04 (row-level). Kept for rollback.
SELECT
  merchantid,
  transactionid,
  txtime,
  txstatus,
  paymentmode,
  amount,
  bankname,
  cardtype,
  cardcountry,
  pg,
  txmsg,
  cardnumber,
  sessionid,
  (
    SELECT
      display
    FROM
      cfsellers.PaymentModes
    WHERE
      code = cfsellers.cftransactions.paymentCode
  ) AS display,
  (
    SELECT
      PEC.cferrordescription
    FROM
      cfsellers.cftransactionerrors CFE
      JOIN cfsellers.pgerrorcodes PEC ON CFE.pgerrorcodeid = PEC.id
    WHERE
      CFE.transactionid = cfsellers.cftransactions.id
    LIMIT
      1
  ) AS cferrordescription,
  (
    SELECT
      PEC.pgerrorcode
    FROM
      cfsellers.cftransactionerrors CFE
      JOIN cfsellers.pgerrorcodes PEC ON CFE.pgerrorcodeid = PEC.id
    WHERE
      CFE.transactionid = cfsellers.cftransactions.id
    LIMIT
      1
  ) AS pgerrorcode
FROM
  cfsellers.cftransactions
WHERE
  1 = 1 [[AND merchantid in {{merchantid}}]] [[AND txtime >= {{start_date}}]] [[AND txtime <= {{end_date}}]] [[AND {{paymentmode}}]]
  AND txstatus != 'INIT_FAILED'
