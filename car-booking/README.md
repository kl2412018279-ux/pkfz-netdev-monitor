# PKFZ Company Car Booking System

Built only with the Microsoft 365 tools PKFZ already has:
**SharePoint** (stores the data), **Power Apps** (the app staff use) and **Power Automate** (approvals, emails and reminders).
You don't need extra licences: everything uses standard connectors (SharePoint, Office 365 Outlook, Approvals, Office 365 Users).

## How it works

```
 Staff (Power Apps)                Power Automate                     People
 ─────────────────                 ──────────────                     ──────
 1. Pick date/time, passengers
 2. App shows only FREE cars  ──►  3. New booking created
                                   4. Checks again for clashes ──► clash: auto-reject + email
                                   5. Gives reference CB-2611-00042
                                   6. Sends approval  ─────────────►  Head of Department
                                   7. Approved / Rejected  ◄─────────  (Teams / Outlook / app)
                                   8. Emails requester + fleet admin
 9. Fleet admin assigns driver,
    records mileage OUT (check-out)
10. Car returned: mileage IN,
    fuel, remarks (check-in)       Daily: reminders for tomorrow's trips,
                                          overdue-return alerts
                                   Weekly: road tax / insurance / service
                                           due within 30 days
```

Booking status flow: `Pending → Approved → Checked Out → Returned`
(or `Rejected` / `Cancelled`). A `Pending` booking already holds the car, so two people can't request the same car for the same time.

## What's in this folder

| Step | File | What you do with it |
|---|---|---|
| 1 | [01-sharepoint/provision-lists.ps1](01-sharepoint/provision-lists.ps1) | Run once: creates all 5 SharePoint lists and columns |
| 1 | [01-sharepoint/LISTS.md](01-sharepoint/LISTS.md) | The same lists described column-by-column, if you prefer to create them by hand |
| 2 | [02-power-apps/POWER-APPS-GUIDE.md](02-power-apps/POWER-APPS-GUIDE.md) | Build the canvas app: screens, controls and every formula to paste |
| 3 | [03-power-automate/FLOWS.md](03-power-automate/FLOWS.md) | Build the 4 flows: approval, cancellation, daily reminders, vehicle compliance |

## Build order (about 1–2 days)

1. **Create a SharePoint site** (e.g. `https://<tenant>.sharepoint.com/sites/FleetBooking`) — or use an existing Admin/GA site.
2. **Create the lists** with the script (or by hand from `LISTS.md`).
3. **Fill in master data**: `Vehicles`, `Departments` (with each HOD), `FleetAdmins`, `Drivers`.
4. **Set permissions** (below).
5. **Build the flows** — start with *Flow 1 (New booking approval)* and test it by adding an item directly in the SharePoint list.
6. **Build the app** and test end-to-end.
7. **Share the app** with staff (an Entra/AD security group is easiest) and pin it in Teams.

## Permissions (important)

| List | All staff | Fleet admins |
|---|---|---|
| Bookings | **Contribute**, with list setting *Advanced settings → Item-level permissions → Read: All items, Create and Edit: Only their own* | Full Control on the site (bypasses the "only their own" rule so they can check cars out/in) |
| Vehicles, Departments, Drivers, FleetAdmins | Read | Edit |

Staff need to *read* all bookings so the app can show which cars are free, but they can only *edit* their own. Approval decisions are written by the flow (it runs under the flow owner's account), so staff can't approve themselves.

## Test checklist before go-live

- [ ] Book a car → HOD receives approval in Outlook/Teams → requester gets an email after the decision.
- [ ] Two people try to book the same car at overlapping times → the second can't see that car in the app; if forced via SharePoint, the flow auto-rejects it.
- [ ] Back-to-back bookings (one ends 12:00, next starts 12:00) are both allowed.
- [ ] Cancel a booking → car becomes free again, fleet admin is notified.
- [ ] Check-out and check-in update the car's current mileage.
- [ ] A booking still "Checked Out" after its end time triggers the overdue email next morning.
- [ ] Times show correctly in Malaysia time (UTC+8) in the app **and** in emails.
- [ ] A non-admin user can't see the Admin screens and can't edit someone else's booking in SharePoint.

## Assumptions you can change

- Approval is **one level** (requester's Head of Department, from the `Departments` list). If the HOD books a car themself, the request goes to the fleet admins instead.
- Drivers are optional per booking (`Need Driver?` yes/no); fleet admin assigns one.
- Working in Malaysia time; flows use the Windows time zone ID `Singapore Standard Time` (UTC+8, same as Malaysia).
