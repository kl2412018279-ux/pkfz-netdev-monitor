# Power Apps — building the app

Canvas app, **Tablet** or **Phone** layout (phone layout recommended — staff book from their phones and Teams mobile).

## 0. Create the app and connect data

1. make.powerapps.com → **Create → Blank app → Blank canvas app** → name `PKFZ Car Booking`.
2. **Data → Add data → SharePoint** → your site → tick `Bookings`, `Vehicles`, `Departments`, `Drivers`, `FleetAdmins`.
3. Also add **Office 365 Users** (used only to pre-select the user's department).
4. **Settings → General → Data row limit** → `2000`.

> Control names below (e.g. `dpStart`) matter because formulas refer to them. Rename each control as you add it.
> If your PC's language uses `,` as decimal separator, Power Apps will show `;` as `;;` and `,` as `;` — it converts automatically when you paste.

## 1. App → OnStart

```powerfx
Set(gblMe, User());
Set(gblIsAdmin,
    !IsBlank(LookUp(FleetAdmins, Lower(Admin.Email) = Lower(User().Email)))
);
ClearCollect(colDepartments, SortByColumns(Departments, "Title"));
// Half-hour time slots 00:00 .. 23:30
ClearCollect(colTimes,
    ForAll(Sequence(48, 0),
        { Label: Text(Time(RoundDown(Value / 2, 0), Mod(Value, 2) * 30, 0), "hh:mm"),
          Minutes: Value * 30 })
);
Set(gblMyDept,
    LookUp(colDepartments, Title = Office365Users.MyProfileV2().department)
)
```

`gblMyDept` only works if the department name in Entra ID/Outlook matches the `Departments` list exactly; otherwise the user just picks it.

## 2. Screens

| Screen | Who | Purpose |
|---|---|---|
| `scrHome` | everyone | Menu |
| `scrNewBooking` | everyone | Choose time → see free cars → submit |
| `scrMyBookings` | everyone | Own bookings, status, cancel |
| `scrSchedule` | everyone | Which car is booked when, for a chosen day |
| `scrAdmin` | fleet admins | Assign driver, check-out, check-in |

### 2.1 scrHome

Four buttons:

| Button | OnSelect | Visible |
|---|---|---|
| Book a car | `Navigate(scrNewBooking, ScreenTransition.Cover)` | |
| My bookings | `Navigate(scrMyBookings)` | |
| Car schedule | `Navigate(scrSchedule)` | |
| Fleet admin | `Navigate(scrAdmin)` | `gblIsAdmin` |

Label: `"Welcome, " & gblMe.FullName`

### 2.2 scrNewBooking

Controls (top to bottom):

| Control | Type | Key properties |
|---|---|---|
| `ddDept` | Dropdown | Items `colDepartments`, Value `Title`, Default `gblMyDept.Title` |
| `dpStart` | Date picker | DefaultDate `Today()` |
| `ddStartTime` | Dropdown | Items `colTimes`, Value `Label`, Default `"08:30"` |
| `dpEnd` | Date picker | DefaultDate `dpStart.SelectedDate` |
| `ddEndTime` | Dropdown | Items `colTimes`, Value `Label`, Default `"17:30"` |
| `txtPax` | Text input | Format `Number`, Default `"1"` |
| `btnCheck` | Button | Text `"Show available cars"` |
| `galCars` | Vertical gallery | Items `colFreeCars` |
| `txtDestination` | Text input | |
| `txtPurpose` | Text input | Mode `Multiline` |
| `tglDriver` | Toggle | Label "I need a driver" |
| `txtPhone` | Text input | Default `Office365Users.MyProfileV2().mobilePhone` |
| `btnSubmit` | Button | Text `"Submit booking"` |

**OnChange** of `dpStart`, `ddStartTime`, `dpEnd`, `ddEndTime`, `txtPax` → `Clear(colFreeCars)`
(so the user can't change the time after picking a car without re-checking).

**`btnCheck.OnSelect`** — finds cars that are free for the whole period:

```powerfx
Set(varStart, DateAdd(dpStart.SelectedDate, ddStartTime.Selected.Minutes, TimeUnit.Minutes));
Set(varEnd,   DateAdd(dpEnd.SelectedDate,   ddEndTime.Selected.Minutes,   TimeUnit.Minutes));
If(
    varEnd <= varStart,
        Notify("End time must be after start time.", NotificationType.Error); Clear(colFreeCars),
    varStart < Now(),
        Notify("Start time is already past.", NotificationType.Error); Clear(colFreeCars),
    // Bookings that overlap the requested period and still hold a car
    ClearCollect(colClash,
        Filter(Bookings,
            StartDateTime < varEnd && EndDateTime > varStart &&
            (Status.Value = "Pending" || Status.Value = "Approved" || Status.Value = "Checked Out")
        )
    );
    ClearCollect(colFreeCars,
        SortByColumns(
            Filter(Vehicles,
                Status.Value = "Available" &&
                Seats >= Value(txtPax.Text) &&
                !(ID in ForAll(colClash, Vehicle.Id))
            ),
            "Seats", SortOrder.Ascending
        )
    );
    If(IsEmpty(colFreeCars),
        Notify("No car is free for that time. Try another time.", NotificationType.Warning))
)
```

Overlap rule: two bookings clash when `existing.Start < new.End AND existing.End > new.Start`. Back-to-back bookings (12:00 end / 12:00 start) do **not** clash.

**`galCars`** template: Title label `ThisItem.Title`, subtitle `ThisItem.Model & " • " & ThisItem.Seats & " seats"`, image `ThisItem.Photo` (if you added it).
TemplateFill: `If(ThisItem.IsSelected, RGBA(0, 120, 212, 0.15), Color.Transparent)`

**`btnSubmit.DisplayMode`**

```powerfx
If(
    !IsBlank(galCars.Selected.ID) && !IsEmpty(colFreeCars) &&
    !IsBlank(ddDept.Selected) && !IsBlank(Trim(txtDestination.Text)) && !IsBlank(Trim(txtPurpose.Text)),
    DisplayMode.Edit, DisplayMode.Disabled
)
```

**`btnSubmit.OnSelect`** — re-checks the car (someone may have booked it seconds ago) and saves:

```powerfx
If(
    !IsEmpty(
        Filter(Bookings,
            Vehicle.Id = galCars.Selected.ID &&
            StartDateTime < varEnd && EndDateTime > varStart &&
            (Status.Value = "Pending" || Status.Value = "Approved" || Status.Value = "Checked Out")
        )
    ),
    Notify("Sorry, this car was just booked by someone else. Please check again.", NotificationType.Error);
    Select(btnCheck),

    IfError(
        Patch(Bookings, Defaults(Bookings), {
            Title:         "NEW",
            Department:    { Id: ddDept.Selected.ID,     Value: ddDept.Selected.Title },
            Vehicle:       { Id: galCars.Selected.ID,    Value: galCars.Selected.Title },
            Purpose:       txtPurpose.Text,
            Destination:   txtDestination.Text,
            Passengers:    Value(txtPax.Text),
            StartDateTime: varStart,
            EndDateTime:   varEnd,
            NeedDriver:    tglDriver.Value,
            ContactPhone:  txtPhone.Text,
            Status:        { Value: "Pending" }
        }),
        Notify("Could not save: " & FirstError.Message, NotificationType.Error),
        Notify("Booking submitted. You'll get an email once your HOD decides.", NotificationType.Success);
        Clear(colFreeCars);
        Reset(txtDestination); Reset(txtPurpose); Reset(tglDriver);
        Navigate(scrMyBookings)
    )
)
```

### 2.3 scrMyBookings

`galMine.Items`

```powerfx
SortByColumns(
    Filter(Bookings, 'Created By'.Email = gblMe.Email),
    "StartDateTime", SortOrder.Descending
)
```

Template labels:

- `ThisItem.Title & "  •  " & ThisItem.Vehicle.Value`
- `Text(ThisItem.StartDateTime, "ddd dd mmm yyyy hh:mm") & " → " & Text(ThisItem.EndDateTime, "dd mmm hh:mm")`
- `ThisItem.Destination`
- Status badge: Text `ThisItem.Status.Value`, Fill:

```powerfx
Switch(ThisItem.Status.Value,
    "Pending",     RGBA(255, 185, 0, 1),
    "Approved",    RGBA(16, 124, 16, 1),
    "Checked Out", RGBA(0, 120, 212, 1),
    "Returned",    RGBA(96, 94, 92, 1),
    RGBA(164, 38, 44, 1))   // Rejected / Cancelled
```

- Comments label (Visible `!IsBlank(ThisItem.ApproverComments)`): `"Approver: " & ThisItem.ApproverComments`

**Cancel button** in the template

- Visible: `ThisItem.Status.Value in ["Pending", "Approved"] && ThisItem.StartDateTime > Now()`
- OnSelect: `Set(varToCancel, ThisItem); Set(varShowConfirm, true)`

Add a confirmation popup (a group: dark rectangle + box + two buttons) with Visible `varShowConfirm`:

- Yes: `Patch(Bookings, varToCancel, { Status: { Value: "Cancelled" } }); Set(varShowConfirm, false); Notify("Booking cancelled.", NotificationType.Success)`
- No: `Set(varShowConfirm, false)`

### 2.4 scrSchedule (who has which car on a day)

- `dpDay` (date picker), Default `Today()`, OnChange:

```powerfx
ClearCollect(colDay,
    Filter(Bookings,
        StartDateTime < DateAdd(dpDay.SelectedDate, 1, TimeUnit.Days) &&
        EndDateTime > dpDay.SelectedDate &&
        (Status.Value = "Pending" || Status.Value = "Approved" || Status.Value = "Checked Out")
    )
)
```

  Also run that same formula at the end of `scrSchedule.OnVisible`.

- `galVehicles.Items`: `SortByColumns(Filter(Vehicles, Status.Value <> "Retired"), "Title")`
  - label: `ThisItem.Title & " (" & ThisItem.Model & ")" & If(ThisItem.Status.Value = "Under Maintenance", "  — IN WORKSHOP", "")`
  - nested gallery `galSlots` inside it, Items: `SortByColumns(Filter(colDay, Vehicle.Id = ThisItem.ID), "StartDateTime")`
    - label: `Text(ThisItem.StartDateTime, "hh:mm") & "–" & Text(ThisItem.EndDateTime, "hh:mm") & "  " & ThisItem.'Created By'.DisplayName & "  (" & ThisItem.Status.Value & ")"`
  - "Free all day" label in the outer template, Visible `IsEmpty(galSlots.AllItems)`

(Bookings that span several days will show their real dates in the times; add `"dd/mm "` to the format if you allow multi-day trips.)

### 2.5 scrAdmin (fleet admins only)

Screen OnVisible: `If(!gblIsAdmin, Navigate(scrHome))`

`galAdmin.Items` — approved trips in the next 7 days plus cars currently out:

```powerfx
SortByColumns(
    Filter(Bookings,
        (Status.Value = "Approved" && StartDateTime < DateAdd(Today(), 8, TimeUnit.Days)) ||
        Status.Value = "Checked Out"
    ),
    "StartDateTime", SortOrder.Ascending
)
```

Template: ref, car, requester (`ThisItem.'Created By'.DisplayName`), times, `If(ThisItem.NeedDriver, "Driver needed: " & Coalesce(ThisItem.Driver.Value, "NOT ASSIGNED"), "Self-drive")`.
Overdue highlight — template Fill: `If(ThisItem.Status.Value = "Checked Out" && ThisItem.EndDateTime < Now(), RGBA(253, 231, 233, 1), Color.Transparent)`

OnSelect of the template: `Set(varB, ThisItem)` — then show a side panel (or navigate to `scrCheck`) with:

| Control | Properties |
|---|---|
| `ddDriver` | Items `Filter(Drivers, Active = true)`, Value `Title`, Default `varB.Driver.Value` |
| `txtMileageOut` | Default `LookUp(Vehicles, ID = varB.Vehicle.Id, CurrentMileage)` |
| `ddFuelOut` | Items `Choices([@Bookings].FuelOut)` |
| `btnCheckOut` | Visible `varB.Status.Value = "Approved"` |
| `txtMileageIn` | |
| `ddFuelIn` | Items `Choices([@Bookings].FuelIn)` |
| `txtRemarks` | Multiline |
| `btnCheckIn` | Visible `varB.Status.Value = "Checked Out"` |

**Save driver** button:

```powerfx
Patch(Bookings, varB, { Driver: { Id: ddDriver.Selected.ID, Value: ddDriver.Selected.Title } });
Notify("Driver assigned.", NotificationType.Success)
```

**`btnCheckOut.OnSelect`**

```powerfx
Set(varB,
    Patch(Bookings, varB, {
        MileageOut:   Value(txtMileageOut.Text),
        FuelOut:      ddFuelOut.Selected,
        CheckedOutAt: Now(),
        Status:       { Value: "Checked Out" }
    })
);
Notify("Car checked out.", NotificationType.Success)
```

**`btnCheckIn.OnSelect`**

```powerfx
If(
    Value(txtMileageIn.Text) < varB.MileageOut,
    Notify("Mileage in cannot be less than mileage out (" & varB.MileageOut & ").", NotificationType.Error),

    Patch(Bookings, varB, {
        MileageIn:     Value(txtMileageIn.Text),
        FuelIn:        ddFuelIn.Selected,
        ReturnedAt:    Now(),
        ReturnRemarks: txtRemarks.Text,
        Status:        { Value: "Returned" }
    });
    Patch(Vehicles, LookUp(Vehicles, ID = varB.Vehicle.Id), { CurrentMileage: Value(txtMileageIn.Text) });
    Notify("Car returned. Distance: " & (Value(txtMileageIn.Text) - varB.MileageOut) & " km", NotificationType.Success);
    Set(varB, Blank())
)
```

Add a fleet-admin link to the SharePoint `Vehicles` list for maintaining cars (status, road tax, insurance) — a separate screen isn't necessary.

## 3. Publish & share

1. **File → Save → Publish**.
2. **Share** with a security group of all staff (users only — not co-owners).
   Power Apps will ask to also share the SharePoint lists; the list permissions in the README are what actually control access.
3. In Teams: **Apps → Built for your org / Power Apps → Add** the app and pin it.

## 4. Common problems

| Problem | Fix |
|---|---|
| Yellow delegation warning on `Filter(Vehicles … ID in …)` | OK — Vehicles is small. Bookings filters above use only delegable operators (`=`, `<`, `>`, `&&`, `||` on dates/choices). |
| Times are 8 hours off | Check the SharePoint site's regional settings: **Site settings → Regional settings → (UTC+08:00) Kuala Lumpur, Singapore**. |
| `'Created By'.Email` returns nothing | Some tenants store emails in a different case. Compare with `Lower()` only on small lists; for Bookings ask IT which form `User().Email` returns (it is normally the UPN). |
| Staff can't see free cars correctly | They need **Read: All items** on Bookings (see README). |
