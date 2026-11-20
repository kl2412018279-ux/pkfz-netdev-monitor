<#
.SYNOPSIS
  Creates the SharePoint lists for the PKFZ Car Booking System.

.DESCRIPTION
  Safe to run more than once: lists and columns that already exist are skipped.

  Requirements (one-time):
    1. PowerShell 7+            https://aka.ms/powershell
    2. PnP.PowerShell module    Install-Module PnP.PowerShell -Scope CurrentUser
    3. An Entra ID app for PnP (required since Sept 2024). A Global/Application
       admin runs ONCE:
         Register-PnPEntraIDAppForInteractiveLogin -ApplicationName "PnP PowerShell PKFZ" -Tenant <tenant>.onmicrosoft.com
       and gives you the Client ID it prints.

.EXAMPLE
  ./provision-lists.ps1 -SiteUrl https://contoso.sharepoint.com/sites/FleetBooking -ClientId 00000000-0000-0000-0000-000000000000

.EXAMPLE
  # Also add a few sample vehicles and departments for testing
  ./provision-lists.ps1 -SiteUrl ... -ClientId ... -SeedSampleData
#>
param(
    [Parameter(Mandatory)] [string] $SiteUrl,
    [Parameter(Mandatory)] [string] $ClientId,
    [switch] $SeedSampleData
)

$ErrorActionPreference = 'Stop'
Connect-PnPOnline -Url $SiteUrl -ClientId $ClientId -Interactive

function Ensure-List([string] $Title) {
    $list = Get-PnPList -Identity $Title -ErrorAction SilentlyContinue
    if (-not $list) {
        Write-Host "Creating list $Title" -ForegroundColor Cyan
        $list = New-PnPList -Title $Title -Url "Lists/$Title" -Template GenericList -OnQuickLaunch
    }
    return $list
}

function Ensure-Field([string] $List, [string] $Xml) {
    $name = ([xml]$Xml).Field.Name
    if (Get-PnPField -List $List -Identity $name -ErrorAction SilentlyContinue) {
        Write-Host "  - $List.$name exists, skipped"
        return
    }
    Write-Host "  + $List.$name"
    Add-PnPFieldFromXml -List $List -FieldXml $Xml | Out-Null
}

function Choice-Xml([string] $Name, [string] $Display, [string[]] $Choices, [string] $Default = '', [bool] $Required = $false) {
    $c = ($Choices | ForEach-Object { "<CHOICE>$([System.Security.SecurityElement]::Escape($_))</CHOICE>" }) -join ''
    $d = if ($Default) { "<Default>$Default</Default>" } else { '' }
    $r = if ($Required) { 'TRUE' } else { 'FALSE' }
    return "<Field Type='Choice' Name='$Name' StaticName='$Name' DisplayName='$Display' Required='$r' Format='Dropdown'>$d<CHOICES>$c</CHOICES></Field>"
}

function Rename-Title([string] $List, [string] $NewName) {
    Set-PnPField -List $List -Identity 'Title' -Values @{ Title = $NewName } | Out-Null
}

function Set-DefaultView([string] $List, [string[]] $Fields) {
    $view = Get-PnPView -List $List | Where-Object { $_.DefaultView } | Select-Object -First 1
    Set-PnPView -List $List -Identity $view.Id -Fields $Fields | Out-Null
}

# ---------------------------------------------------------------- Vehicles
$vehicles = Ensure-List 'Vehicles'
Rename-Title 'Vehicles' 'Plate Number'
Ensure-Field 'Vehicles' "<Field Type='Text' Name='Model' StaticName='Model' DisplayName='Model' />"
Ensure-Field 'Vehicles' (Choice-Xml 'VehicleType' 'Vehicle Type' @('Sedan', 'MPV', '4x4 / Pickup', 'Van', 'Bus'))
Ensure-Field 'Vehicles' "<Field Type='Number' Name='Seats' StaticName='Seats' DisplayName='Seats' Decimals='0' Min='1' Required='TRUE' />"
Ensure-Field 'Vehicles' (Choice-Xml 'Status' 'Status' @('Available', 'Under Maintenance', 'Retired') 'Available' $true)
Ensure-Field 'Vehicles' "<Field Type='Number' Name='CurrentMileage' StaticName='CurrentMileage' DisplayName='Current Mileage (km)' Decimals='0' />"
Ensure-Field 'Vehicles' "<Field Type='DateTime' Name='RoadTaxExpiry' StaticName='RoadTaxExpiry' DisplayName='Road Tax Expiry' Format='DateOnly' />"
Ensure-Field 'Vehicles' "<Field Type='DateTime' Name='InsuranceExpiry' StaticName='InsuranceExpiry' DisplayName='Insurance Expiry' Format='DateOnly' />"
Ensure-Field 'Vehicles' "<Field Type='DateTime' Name='NextServiceDate' StaticName='NextServiceDate' DisplayName='Next Service Date' Format='DateOnly' />"
Ensure-Field 'Vehicles' "<Field Type='Number' Name='NextServiceMileage' StaticName='NextServiceMileage' DisplayName='Next Service Mileage (km)' Decimals='0' />"
Ensure-Field 'Vehicles' "<Field Type='Note' Name='Notes' StaticName='Notes' DisplayName='Notes' RichText='FALSE' NumLines='4' />"
# Image columns can't be created reliably from XML; add a column "Photo" of type Image by hand if wanted.
Set-DefaultView 'Vehicles' @('LinkTitle', 'Model', 'VehicleType', 'Seats', 'Status', 'CurrentMileage', 'RoadTaxExpiry', 'InsuranceExpiry', 'NextServiceDate')

# ---------------------------------------------------------------- Departments
$departments = Ensure-List 'Departments'
Rename-Title 'Departments' 'Department'
Ensure-Field 'Departments' "<Field Type='User' Name='HOD' StaticName='HOD' DisplayName='Head of Department' UserSelectionMode='PeopleOnly' Required='TRUE' />"
Set-DefaultView 'Departments' @('LinkTitle', 'HOD')

# ---------------------------------------------------------------- FleetAdmins
$null = Ensure-List 'FleetAdmins'
Rename-Title 'FleetAdmins' 'Unit'
Ensure-Field 'FleetAdmins' "<Field Type='User' Name='Admin' StaticName='Admin' DisplayName='Admin' UserSelectionMode='PeopleOnly' Required='TRUE' />"
Set-DefaultView 'FleetAdmins' @('LinkTitle', 'Admin')

# ---------------------------------------------------------------- Drivers
$drivers = Ensure-List 'Drivers'
Rename-Title 'Drivers' 'Driver Name'
Ensure-Field 'Drivers' "<Field Type='Text' Name='Phone' StaticName='Phone' DisplayName='Phone' />"
Ensure-Field 'Drivers' "<Field Type='DateTime' Name='LicenseExpiry' StaticName='LicenseExpiry' DisplayName='Licence Expiry' Format='DateOnly' />"
Ensure-Field 'Drivers' "<Field Type='Boolean' Name='Active' StaticName='Active' DisplayName='Active'><Default>1</Default></Field>"
Set-DefaultView 'Drivers' @('LinkTitle', 'Phone', 'LicenseExpiry', 'Active')

# ---------------------------------------------------------------- Bookings
$null = Ensure-List 'Bookings'
Rename-Title 'Bookings' 'Booking Ref'
$fuel = @('Full', '3/4', '1/2', '1/4', 'Empty')
Ensure-Field 'Bookings' "<Field Type='Lookup' Name='Department' StaticName='Department' DisplayName='Department' List='{$($departments.Id)}' ShowField='Title' Required='TRUE' />"
Ensure-Field 'Bookings' "<Field Type='Lookup' Name='Vehicle' StaticName='Vehicle' DisplayName='Vehicle' List='{$($vehicles.Id)}' ShowField='Title' Required='TRUE' />"
Ensure-Field 'Bookings' "<Field Type='Note' Name='Purpose' StaticName='Purpose' DisplayName='Purpose' RichText='FALSE' NumLines='3' Required='TRUE' />"
Ensure-Field 'Bookings' "<Field Type='Text' Name='Destination' StaticName='Destination' DisplayName='Destination' Required='TRUE' />"
Ensure-Field 'Bookings' "<Field Type='Number' Name='Passengers' StaticName='Passengers' DisplayName='Passengers' Decimals='0' Min='1' />"
Ensure-Field 'Bookings' "<Field Type='DateTime' Name='StartDateTime' StaticName='StartDateTime' DisplayName='Start' Format='DateTime' Required='TRUE' Indexed='TRUE' />"
Ensure-Field 'Bookings' "<Field Type='DateTime' Name='EndDateTime' StaticName='EndDateTime' DisplayName='End' Format='DateTime' Required='TRUE' Indexed='TRUE' />"
Ensure-Field 'Bookings' "<Field Type='Boolean' Name='NeedDriver' StaticName='NeedDriver' DisplayName='Need Driver?'><Default>0</Default></Field>"
Ensure-Field 'Bookings' "<Field Type='Lookup' Name='Driver' StaticName='Driver' DisplayName='Driver' List='{$($drivers.Id)}' ShowField='Title' />"
Ensure-Field 'Bookings' "<Field Type='Text' Name='ContactPhone' StaticName='ContactPhone' DisplayName='Contact Phone' />"
Ensure-Field 'Bookings' (Choice-Xml 'Status' 'Status' @('Pending', 'Approved', 'Rejected', 'Cancelled', 'Checked Out', 'Returned') 'Pending' $true)
Ensure-Field 'Bookings' "<Field Type='Text' Name='ApprovedBy' StaticName='ApprovedBy' DisplayName='Decision By' />"
Ensure-Field 'Bookings' "<Field Type='Note' Name='ApproverComments' StaticName='ApproverComments' DisplayName='Approver Comments' RichText='FALSE' NumLines='3' />"
Ensure-Field 'Bookings' "<Field Type='Number' Name='MileageOut' StaticName='MileageOut' DisplayName='Mileage Out (km)' Decimals='0' />"
Ensure-Field 'Bookings' (Choice-Xml 'FuelOut' 'Fuel Out' $fuel)
Ensure-Field 'Bookings' "<Field Type='DateTime' Name='CheckedOutAt' StaticName='CheckedOutAt' DisplayName='Checked Out At' Format='DateTime' />"
Ensure-Field 'Bookings' "<Field Type='Number' Name='MileageIn' StaticName='MileageIn' DisplayName='Mileage In (km)' Decimals='0' />"
Ensure-Field 'Bookings' (Choice-Xml 'FuelIn' 'Fuel In' $fuel)
Ensure-Field 'Bookings' "<Field Type='DateTime' Name='ReturnedAt' StaticName='ReturnedAt' DisplayName='Returned At' Format='DateTime' />"
Ensure-Field 'Bookings' "<Field Type='Note' Name='ReturnRemarks' StaticName='ReturnRemarks' DisplayName='Return Remarks' RichText='FALSE' NumLines='3' />"

# Index the columns the app and flows filter on
foreach ($f in 'StartDateTime', 'EndDateTime', 'Status') {
    Set-PnPField -List 'Bookings' -Identity $f -Values @{ Indexed = $true } | Out-Null
}
Set-DefaultView 'Bookings' @('LinkTitle', 'Vehicle', 'StartDateTime', 'EndDateTime', 'Status', 'Department', 'Destination', 'Author', 'Driver')

# ---------------------------------------------------------------- Sample data
if ($SeedSampleData) {
    Write-Host 'Adding sample data' -ForegroundColor Cyan
    $samples = @(
        @{ Title = 'WSAMPLE 1'; Model = 'Toyota Vios'; VehicleType = 'Sedan'; Seats = 4; Status = 'Available'; CurrentMileage = 45210 },
        @{ Title = 'WSAMPLE 2'; Model = 'Toyota Innova'; VehicleType = 'MPV'; Seats = 7; Status = 'Available'; CurrentMileage = 80312 },
        @{ Title = 'WSAMPLE 3'; Model = 'Toyota Hilux'; VehicleType = '4x4 / Pickup'; Seats = 4; Status = 'Available'; CurrentMileage = 61002 },
        @{ Title = 'WSAMPLE 4'; Model = 'Toyota Hiace'; VehicleType = 'Van'; Seats = 12; Status = 'Under Maintenance'; CurrentMileage = 120540 }
    )
    foreach ($v in $samples) { Add-PnPListItem -List 'Vehicles' -Values $v | Out-Null }
    Write-Host 'Sample vehicles added. Add Departments (with HOD) and FleetAdmins yourself - they need real people.'
}

Write-Host "`nDone. Next: fill Departments, FleetAdmins, Drivers, Vehicles, then set permissions (see README)." -ForegroundColor Green
