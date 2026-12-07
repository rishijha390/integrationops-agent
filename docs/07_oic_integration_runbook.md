# OIC Integration Runbook: Salesforce to Oracle Subscription Management
Nimbus Cloud Pvt. Ltd. · Integration Team · Runbook OPS-OIC-06 · Version 3.1 · Effective 1 June 2026

## 1. Overview
1.1 The integration SF_TO_OSS_SUB_SYNC picks up subscription orders from Salesforce every 15 minutes, transforms them and calls Fusion REST APIs to create or update records in Oracle Subscription Management.
1.2 Each order is written to the staging table XX_SUB_ORDER_STG with a sync status of NEW, SUCCESS or FAILED.

## 2. Monitoring
2.1 The on-call engineer checks the OIC monitoring dashboard at 10:00 AM and 4:00 PM IST every business day.
2.2 An alert email is sent automatically when more than 5 orders fail within one hour.

## 3. Common error codes
3.1 OIC-SUB-1042, Customer account not found: the Salesforce account has no matching customer in Oracle. Fix: create or map the customer account in Oracle, then resubmit the order.
3.2 OIC-SUB-2210, Invalid plan code: the plan sent by Salesforce is not one of BASIC, PRO or ENTERPRISE. Fix: correct the plan in Salesforce; do not edit the staging table directly.
3.3 OIC-SUB-3005, Duplicate order reference: the order was already processed. Fix: mark the staging record as SUCCESS after confirming the subscription exists in Oracle; do not resubmit.
3.4 OIC-SUB-4401, Authentication failed: the integration credentials have expired. Fix: rotate the credentials in the OIC connection and test the connection before resubmitting.
3.5 OIC-SUB-5003, Fusion API timeout: Oracle did not respond within 120 seconds. Fix: resubmit once; if it fails again, escalate.

## 4. Resubmission rules
4.1 A failed instance may be resubmitted a maximum of 3 times. After 3 failures, escalate instead of resubmitting.
4.2 Never resubmit orders with error OIC-SUB-3005, because this can create duplicate subscriptions.
4.3 Every resubmission must be recorded in the ticket with the instance ID.

## 5. Escalation
5.1 Level 1: on-call integration engineer, response within 1 hour.
5.2 Level 2: integration lead, if not resolved within 4 hours or if more than 20 orders are affected.
5.3 Level 3: Oracle support service request, for platform issues such as repeated OIC-SUB-5003 timeouts.
