# Power Automate flows

Build these in make.powerautomate.com. Create them inside a **Solution** (Solutions → New solution "PKFZ Car Booking") so the app and flows can be moved/backed up together.

**Owner account:** ideally create the flows with a service account (e.g. `fleet.booking@…`) and add a second co-owner, so flows don't stop when a staff member leaves. The SharePoint connection of that account needs **Edit** on the `Bookings` list.

Expressions below go in the **Expression** tab (fx) of the dynamic-content box.
Time zone for Malaysia in all "Convert time zone" actions / `convertFromUtc()`: **`Singapore Standard Time`** (UTC+08:00).

---

## Flow 1 — New booking: clash check + HOD approval

**Trigger:** SharePoint – *When an item is created* → Site: your site, List: `Bookings`

**1. Compose `Ref`**

```
concat('CB-', formatDateTime(utcNow(), 'yyMM'), '-', formatNumber(triggerOutputs()?['body/ID'], '00000'))
```

**2. Compose `StartLocal`** and **`EndLocal`** (for emails)

```
formatDateTime(convertFromUtc(triggerOutputs()?['body/StartDateTime'], 'Singapore Standard Time'), 'ddd, dd MMM yyyy h:mm tt')
formatDateTime(convertFromUtc(triggerOutputs()?['body/EndDateTime'],   'Singapore Standard Time'), 'ddd, dd MMM yyyy h:mm tt')
```

**2b. Fleet admin emails** — *Get items* (`FleetAdmins`) → *Select* (From: its `value`; switch Map to text mode; Map: `item()?['Admin/Email']`) → *Initialize variable* `AdminEmails` (String) = `join(body('Select'), ';')`.

**3. SharePoint – Get items** (rename to `Get clashes`) → List `Bookings`, *Filter Query*:

```
VehicleId eq @{triggerOutputs()?['body/Vehicle/Id']} and ID ne @{triggerOutputs()?['body/ID']} and StartDateTime lt '@{triggerOutputs()?['body/EndDateTime']}' and EndDateTime gt '@{triggerOutputs()?['body/StartDateTime']}' and (Status eq 'Pending' or Status eq 'Approved' or Status eq 'Checked Out')
```

Top Count: `1`

**4. Condition:** `length(outputs('Get_clashes')?['body/value'])` *is greater than* `0`

- **If yes (clash)**
  1. SharePoint – *Update item* → Id = trigger `ID`, Title = `Ref`, Status = `Rejected`, ApproverComments = `Automatically rejected: the car is already booked for this time. Please book another car or time.`
  2. Office 365 Outlook – *Send an email (V2)* → To: trigger `Created By Email`, Subject: `Car booking @{outputs('Ref')} could not be accepted`, Body: car, times and the reason.
  3. *Terminate* → Status `Succeeded`.

**5. SharePoint – Get item** (rename `Get department`) → List `Departments`, Id: `triggerOutputs()?['body/Department/Id']`

**6. Compose `Approver`** — HOD, or fleet admins when the requester is the HOD:

```
if(equals(toLower(outputs('Get_department')?['body/HOD/Email']), toLower(triggerOutputs()?['body/Author/Email'])), variables('AdminEmails'), outputs('Get_department')?['body/HOD/Email'])
```


**7. SharePoint – Update item** → Id = trigger ID, Title = `Ref`, Status = `Pending`.

> **Every "Update item" action:** the designer marks the list's required columns (Department, Vehicle, Purpose, Destination, Start, End, Status) as required. Fill them with the trigger's own values (e.g. Vehicle Id = `triggerOutputs()?['body/Vehicle/Id']`) so nothing is overwritten with blanks. Optional columns left empty are not changed.

**8. Approvals – *Start and wait for an approval***

- Approval type: **Approve/Reject – First to respond**
- Title: `Car booking @{outputs('Ref')} – @{triggerOutputs()?['body/Vehicle/Value']}`
- Assigned to: `Approver` output
- Details (Markdown):

```
**Requested by:** @{triggerOutputs()?['body/Author/DisplayName']}
**Department:** @{triggerOutputs()?['body/Department/Value']}
**Car:** @{triggerOutputs()?['body/Vehicle/Value']}
**From:** @{outputs('StartLocal')}
**To:** @{outputs('EndLocal')}
**Destination:** @{triggerOutputs()?['body/Destination']}
**Passengers:** @{triggerOutputs()?['body/Passengers']}
**Driver needed:** @{if(triggerOutputs()?['body/NeedDriver'], 'Yes', 'No')}

**Purpose:** @{triggerOutputs()?['body/Purpose']}
```

- Item link: the item's `Link to item`; Item link description: `Open booking`
- *Settings* (… menu on the action) → **Timeout** `P3D` (3 days).

**9. Condition:** `outputs('Start_and_wait_for_an_approval')?['body/outcome']` *is equal to* `Approve`

- **If yes**
  1. *Update item* → Status `Approved`, ApprovedBy = `first(outputs('Start_and_wait_for_an_approval')?['body/responses'])?['responder/displayName']`, ApproverComments = `first(outputs('Start_and_wait_for_an_approval')?['body/responses'])?['comments']`
  2. *Send an email (V2)* → To requester, CC `AdminEmails`, Subject `APPROVED: car booking @{outputs('Ref')}`, Body: car, times, "Please collect the key from <GA counter> and record the mileage."
- **If no**
  1. *Update item* → Status `Rejected`, ApprovedBy, ApproverComments (same expressions).
  2. *Send an email (V2)* → To requester, Subject `REJECTED: car booking @{outputs('Ref')}`, include the comments.

**10. Timeout branch** (so the car isn't held forever if the HOD never answers):
add a parallel *Update item* after the approval action and set **Configure run after → has timed out** only. Status `Rejected`, ApproverComments `No decision from approver within 3 days. Please book again or contact your HOD.` + email the requester.

> **Why check clashes again in the flow?** The app already hides booked cars, but two people pressing *Submit* at the same second, or someone adding an item directly in SharePoint, could still create a double booking. The flow is the final guard. Optionally set the trigger's **Settings → Concurrency control → On, Degree of parallelism 1** so bookings are processed one at a time.

---

## Flow 2 — Booking cancelled → notify

**Trigger:** SharePoint – **When an item is created or modified** (`Bookings`) with
*Settings → Trigger conditions*:

```
@equals(triggerOutputs()?['body/Status/Value'], 'Cancelled')
```

Steps:

1. *Get items* `FleetAdmins` → *Select* emails → `join(…, ';')` (same as Flow 1).
2. *Send an email (V2)* → To admins (and the HOD if it was already approved), Subject `Cancelled: car booking @{triggerOutputs()?['body/Title']}`, Body: car + times — "The car is free again."

If the item may be edited after cancelling, add a Yes/No column `CancelNotified`, set it to Yes at the end of this flow and extend the trigger condition with `@and(equals(...,'Cancelled'), not(equals(triggerOutputs()?['body/CancelNotified'], true)))`.

(Optional: if an approval is still waiting, the HOD will simply get "Approved/Rejected" for a cancelled booking — add a check at Flow 1 step 9: *Get item* the booking again and skip the update if its Status is `Cancelled`.)

---

## Flow 3 — Daily: trip reminders + overdue returns

**Trigger:** *Recurrence* → Every 1 Day, Time zone `(UTC+08:00) Kuala Lumpur, Singapore`, At these hours `7`, minutes `0`.

**A. Reminders for tomorrow's trips**

1. Compose `TomorrowStartUtc`: `convertToUtc(formatDateTime(addDays(convertFromUtc(utcNow(),'Singapore Standard Time'),1),'yyyy-MM-dd'), 'Singapore Standard Time')`
2. Compose `TomorrowEndUtc`: `addDays(outputs('TomorrowStartUtc'), 1)`
3. *Get items* `Bookings`, Filter Query:
   `Status eq 'Approved' and StartDateTime ge '@{outputs('TomorrowStartUtc')}' and StartDateTime lt '@{outputs('TomorrowEndUtc')}'`
4. *Apply to each* → *Send an email (V2)* to `items('Apply_to_each')?['Author/Email']`: "Reminder: your car `Vehicle/Value` is booked tomorrow at <local time>. Driver: `Driver/Value`."
   Also send one summary email to the fleet admins listing tomorrow's trips (use *Create HTML table* on the Get items output).

**B. Overdue returns**

1. *Get items* `Bookings`, Filter Query: `Status eq 'Checked Out' and EndDateTime lt '@{utcNow()}'`
2. *Condition* `length(body('Get_items_overdue')?['value'])` greater than 0 →
   *Create HTML table* (columns: Ref = `item()?['Title']`, Car = `item()?['Vehicle/Value']`, Requester = `item()?['Author/DisplayName']`, Due = `convertFromUtc(item()?['EndDateTime'],'Singapore Standard Time','dd MMM h:mm tt')`)
   → email fleet admins "Cars not yet returned", and *Apply to each* → email each requester.

**C. Unassigned drivers** (optional) — *Get items* `Status eq 'Approved' and NeedDriver eq 1 and DriverId eq null and StartDateTime lt '@{addDays(utcNow(),2)}'` → email admins.

---

## Flow 4 — Weekly: vehicle & driver compliance

**Trigger:** *Recurrence* → Every 1 Week on Monday, 8:00, Kuala Lumpur time zone.

1. Compose `Limit`: `formatDateTime(addDays(utcNow(), 30), 'yyyy-MM-dd')`
2. *Get items* `Vehicles`, Filter Query:
   `Status ne 'Retired' and (RoadTaxExpiry le '@{outputs('Limit')}' or InsuranceExpiry le '@{outputs('Limit')}' or NextServiceDate le '@{outputs('Limit')}')`
3. *Get items* `Drivers`, Filter Query: `Active eq 1 and LicenseExpiry le '@{outputs('Limit')}'`
4. Two *Create HTML table* actions (Plate, Model, Road tax, Insurance, Next service / Driver, Licence expiry).
5. *Condition* — either list not empty → *Send an email (V2)* to fleet admins: "Due within 30 days".

Also worth adding: cars whose `CurrentMileage` ≥ `NextServiceMileage` — Get items can't compare two columns, so use *Filter array* on all Vehicles: `@greaterOrEquals(item()?['CurrentMileage'], item()?['NextServiceMileage'])`.

---

## Testing tips

- Test Flow 1 first by adding an item directly in the SharePoint `Bookings` list (fill Department, Vehicle, Start, End).
- Then add a second item with the same car and overlapping time → must be auto-rejected.
- Use *Test → Manually* on the recurrence flows instead of waiting for 7 am.
- Approvals appear in **Outlook** (actionable email), the **Teams Approvals app**, and make.powerautomate.com → Action items → Approvals.
