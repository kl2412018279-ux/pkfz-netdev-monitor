# SharePoint lists

Create these 5 lists in the same site. **Use the exact internal names** (the name you type the first time you create a column) — the Power Apps formulas and flows rely on them. You can rename the *display* name afterwards.

> Tip: when creating a column by hand, first type the internal name with no spaces (e.g. `StartDateTime`), save, then rename it to a friendly label ("Start date & time").

## 1. Vehicles

| Internal name | Type | Notes |
|---|---|---|
| Title | Single line (built-in) | Rename to **Plate Number**, e.g. `WXX 1234` |
| Model | Single line | e.g. Toyota Innova |
| VehicleType | Choice | Sedan, MPV, 4x4 / Pickup, Van, Bus |
| Seats | Number | Passenger capacity (not counting driver) |
| Status | Choice | **Available** (default), Under Maintenance, Retired |
| CurrentMileage | Number | Updated automatically at check-in |
| RoadTaxExpiry | Date only | |
| InsuranceExpiry | Date only | |
| NextServiceDate | Date only | |
| NextServiceMileage | Number | |
| Photo | Image | Optional |
| Notes | Multiple lines | |

## 2. Departments

| Internal name | Type | Notes |
|---|---|---|
| Title | built-in | Department name, e.g. *Information Technology* |
| HOD | Person | Head of Department — the approver |

## 3. FleetAdmins

| Internal name | Type | Notes |
|---|---|---|
| Title | built-in | Free text (e.g. "GA Unit") |
| Admin | Person | Each fleet admin is one row. Controls who sees the Admin screens and who gets admin emails |

## 4. Drivers

| Internal name | Type | Notes |
|---|---|---|
| Title | built-in | Driver name |
| Phone | Single line | |
| LicenseExpiry | Date only | Included in the weekly compliance email |
| Active | Yes/No | Default Yes |

## 5. Bookings

`Created By` is the requester — no separate "Requester" column is needed.

| Internal name | Type | Notes |
|---|---|---|
| Title | built-in | Rename to **Booking Ref**. App saves "NEW"; flow sets `CB-yyMM-00042` |
| Department | Lookup → Departments (Title) | Decides the approver |
| Vehicle | Lookup → Vehicles (Title) | |
| Purpose | Multiple lines (plain text) | |
| Destination | Single line | |
| Passengers | Number | |
| StartDateTime | Date **and time** | Index this column |
| EndDateTime | Date **and time** | Index this column |
| NeedDriver | Yes/No | |
| Driver | Lookup → Drivers (Title) | Set by fleet admin |
| ContactPhone | Single line | |
| Status | Choice | **Pending** (default), Approved, Rejected, Cancelled, Checked Out, Returned. Index this column |
| ApprovedBy | Single line | Filled by flow |
| ApproverComments | Multiple lines | Filled by flow |
| MileageOut | Number | Check-out |
| FuelOut | Choice | Full, 3/4, 1/2, 1/4, Empty |
| CheckedOutAt | Date and time | |
| MileageIn | Number | Check-in |
| FuelIn | Choice | Full, 3/4, 1/2, 1/4, Empty |
| ReturnedAt | Date and time | |
| ReturnRemarks | Multiple lines | Damage, issues, etc. |

### Why index?
SharePoint lists slow down / hit the "5,000 item view threshold" on filters over unindexed columns. Index **StartDateTime, EndDateTime, Status** (List settings → Indexed columns). The script does this for you.
