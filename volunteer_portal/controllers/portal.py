# Exceptions
from werkzeug.exceptions import Forbidden, NotFound

from odoo import fields
from odoo.exceptions import UserError
from odoo.http import request, route

# Translations
from odoo.tools.translate import _

from odoo.addons.portal.controllers.portal import CustomerPortal


class VolunteerPortal(CustomerPortal):

    # Counters + badges - inherited class from Odoo "portal" module
    def _prepare_home_portal_values(self, counters):
        """Values for /my & /my/home routes template rendering.

        Includes the record count for the displayed badges.
        where 'counters' is the list of the displayed badges
        and so the list to compute.
        """
        # Values = counters values of all other Odoo apps on the portal
        # super() retrieves dictionary (values) containing all data from other Odoo apps
        values = super()._prepare_home_portal_values(counters)
        # if portal requested 'shifts' badge, do the query
        if "volunteer_upcoming_participation_count" in counters:
            volunteer = self._get_current_volunteer()
            # Creating a "now" variable for UTC (not server local time)
            now = fields.Datetime.now()
            domain = [
                ("volunteer_id", "=", volunteer.id),
                ("shift_start_time", ">=", now),
                ("registration_state", "=", "confirmed"),
            ]

            # ? "Workaround" to show 0 count - parsing int -> str, so 0 is truthy
            count = (
                request.env["volunteer.shift.participation"].sudo().search_count(domain)
            )
            # Retrieving volunteer's own upcoming confirmed participations count (values)
            values["volunteer_upcoming_participation_count"] = str(count)

        return values

    # Definitions of private methods (helpers)
    def _get_current_volunteer(self):
        """The volunteer linked to the logged-in user, or "403"."""

        # Checking connected volunteer's ID (session)
        volunteer = (
            request.env["volunteer.volunteer"]
            .sudo()
            .search([("partner_id", "=", request.env.user.partner_id.id)], limit=1)
        )
        # If not a volunteer -> not authorized
        if not volunteer:
            raise Forbidden(_("UNAUTHORIZED PAGE"))
        return volunteer

    def _get_own_participation(self, participation_id, volunteer):
        """The participation, if it exists, and belongs to the volunteer, or 403."""

        # Checking that this participation exists / belongs to connected volunteer...
        participation = (
            request.env["volunteer.shift.participation"].sudo().browse(participation_id)
        )
        # If not -> not authorized
        if not participation.exists() or participation.volunteer_id.id != volunteer.id:
            raise Forbidden(_("UNAUTHORIZED PAGE"))
        return participation

    def _cancel_participation(self, participation, now):
        """Apply the cancel participation logic. Returns (errors or success)."""

        # Errors and success catching to give the volunteer feedback messages
        errors, success = {}, {}
        # A participation is cancellable only if shift participation is confirmed
        if participation.registration_state != "confirmed":
            errors[participation.id] = _(
                "Your participation to this shift has already been canceled."
            )
        # A participation is cancellable only if shift has not started
        # Validation rule (@api.constrains) is not defined in model
        elif participation.shift_start_time < now:
            errors[participation.id] = _(
                "You cannot cancel a participation to a shift that has already started."
            )
        else:
            try:
                # Cancel participation
                participation.registration_state = "canceled"
                # Success message
                success[participation.id] = _(
                    "You successfully canceled your participation to this shift."
                )

            # Catching other errors, defined in model
            except UserError:
                errors[participation.id] = _(
                    "Your participation to this shift could not be canceled."
                )

        return errors, success

    def _get_co_shifters(self, shift, volunteer):
        """Co-shifters for this shift."""

        # Fetching confirmed participations for this shift
        domain = [
            ("shift_id", "=", shift.id),
            ("registration_state", "=", "confirmed"),
            # Excluding vol's own participation
            ("volunteer_id", "!=", volunteer.id),
        ]
        return request.env["volunteer.shift.participation"].sudo().search(domain)

    def _get_time_before_shift(self, start_shift):
        """Time remaining before shift - from today to one week"""

        # Getting the connected volunteer's timezone
        vol = request.env.user
        # 'today' in volunteer's timezone
        today = fields.Date.context_today(vol)
        # Conversion from UTC to local datetime, keeping just date
        start_day = fields.Datetime.context_timestamp(vol, start_shift).date()
        delta = (start_day - today).days
        if delta == 0:
            return _("Today")
        if delta == 1:
            return _("Tomorrow")
        if 2 <= delta <= 6:
            # "%s" = value of delta
            return _("In %s days") % delta
        if delta == 7:
            return _("In one week")

        return ""

    def _register_for_shift(self, volunteer, shift, now):
        """Apply the register for a shift logic. Returns (errors or success)."""

        # Errors and success catching to give the volunteer feedback messages
        errors, success = {}, {}
        # Creating a shortcut variable to access records in the model
        Participation = request.env["volunteer.shift.participation"].sudo()

        # Validation rule (@api.constrains) is not defined in model
        # A registration is possible only for upcoming shifts [additional guard]
        if shift.start_time < now:
            errors[shift.id] = _("You cannot register to a past shift.")
            return errors, success

        # Validation rule (@api.constrains) is not defined in model (includes "Draft")
        # A registration is possible only for "confirmed"-stage shifts [additional guard]
        if shift.state != "confirmed":
            errors[shift.id] = _("This shift is closed for registration")
            return errors, success

        # Validation rule (@api.constrains) is not defined in model
        # A re-registration should not be possible [additional guard]
        if Participation.search_count(
            [("volunteer_id", "=", volunteer.id), ("shift_id", "=", shift.id)]
        ):
            errors[shift.id] = _("You already have a participation to this shift.")
            return errors, success

        try:
            # Creating a savepoint in DB before creating a record
            with request.env.cr.savepoint():

                # Register for shift ( = Create a new participation)
                Participation.create(
                    {
                        "volunteer_id": volunteer.id,
                        "shift_id": shift.id,
                        "registration_state": "confirmed",
                        "registration_type": "website",
                    }
                )

                # "create" -> flushing forces models'validation rules to be checked now
                # so any ValidationErrors is caught in the Except
                request.env.flush_all()

            # Success message
            success[shift.id] = _(
                "You successfully registered your participation for this shift."
            )

        # Catching other errors, defined in model
        # Generic message
        # (confirmed stage, available slots, vol not already reg + conf)
        except UserError:
            errors[shift.id] = _("Your registration to this shift did not succeed.")

        return errors, success

    # * All upcoming shift participations

    @route(
        "/my/upcoming-shifts",
        type="http",
        auth="user",
        # header + footer
        website=True,
        methods=["GET", "POST"],
    )
    def my_upcoming_shifts(self, **kw):
        """Get all connected volunteer's upcoming shift participations."""

        # SECURITY - Checking that the right user is logged-in
        volunteer = self._get_current_volunteer()
        # Creating a shortcut variable to access records in the model
        Participation = request.env["volunteer.shift.participation"].sudo()
        # Filtering DB to only get connected volunteer's OWN data
        domain = [("volunteer_id", "=", volunteer.id)]
        # Creating a "now" variable for UTC (not server local time)
        now = fields.Datetime.now()
        # Errors and success catching to give the volunteer feedback
        errors, success = {}, {}

        # POST
        if request.httprequest.method == "POST":
            # Cancel participation form handling
            if request.params.get("action") == "cancel_participation":
                # SECURITY - Checking that this participation belongs to this volunteer
                participation = self._get_own_participation(
                    int(request.params.get("participation_id")), volunteer
                )
                # Apply cancel participation or error
                errors, success = self._cancel_participation(participation, now)

            # elif request.params.get("action") == "other_form"
            # pass

        # GET

        # Upcoming shifts participations
        upcoming_participations = Participation.search(
            domain + [("shift_start_time", ">=", now)], order="shift_start_time asc"
        )

        # Time badge: time remaining before shift (today -> one week)
        time_badge = {}
        for p in upcoming_participations:
            time_badge[p.id] = self._get_time_before_shift(p.shift_start_time)

        # Values to be passed to this template
        values = {
            "participations": upcoming_participations,
            # Dict
            "time_badge": time_badge,
            # Portal breadcrumb
            "page_name": "volunteer_shifts",
            "page_title": _("My upcoming shifts"),
            # Accessibility
            "active_page": "upcoming",
            "no_shifts": _("No upcoming shifts!"),
            # Reference for "upcoming shift details" route
            "details_url": "/my/upcoming-shifts",
            # List of upcoming shifts only
            "my_shifts_list": "upcoming",
            "success": success,
            "errors": errors,
        }
        # Rendering the shared shifts list template
        return request.render("volunteer_portal.my_shifts_list", values)

    # * All past shift participations

    @route(
        "/my/past-shifts",
        type="http",
        auth="user",
        # header + footer
        website=True,
        methods=["GET"],
    )
    def my_past_shifts(self, **kw):
        """Get all connected volunteer's past shift participations."""

        # SECURITY - Checking that the right user is logged-in
        volunteer = self._get_current_volunteer()
        # Creating a shortcut variable to access records in the model
        Participation = request.env["volunteer.shift.participation"].sudo()
        # Filtering DB to only get connected volunteer's own data
        domain = [("volunteer_id", "=", volunteer.id)]
        # Creating a "now" variable for UTC (not server local time)
        now = fields.Datetime.now()
        # Errors and success catching to give the volunteer feedback
        errors, success = {}, {}

        # if request.params.get("action") == "form"
        # pass

        # GET

        # Past confirmed shifts participations
        past_participations = Participation.search(
            domain
            + [
                ("shift_start_time", "<", now),
                ("registration_state", "=", "confirmed"),
            ],
            order="shift_start_time desc",
        )

        # Values to be passed to this template
        values = {
            "participations": past_participations,
            # Empty dict (falsy) for past to avoid shared template crash
            "time_badge": {},
            # Portal breadcrumb
            "page_name": "volunteer_shifts",
            "page_title": _("My past shifts"),
            # Accessibility
            "active_page": "past",
            "no_shifts": _("No past shifts!"),
            # Reference for "past shift details" route
            "details_url": "/my/past-shifts",
            # List of past shifts only
            "my_shifts_list": "past",
            "success": success,
            "errors": errors,
        }
        # Rendering the shared shifts list template
        return request.render("volunteer_portal.my_shifts_list", values)

    # * Register for a shift

    @route(
        "/my/available-shifts",
        type="http",
        auth="user",
        # header + footer
        website=True,
        methods=["GET", "POST"],
    )
    def my_available_shifts(self, **kw):
        """Get all available shifts and register your participation for a shift"""

        # SECURITY - Checking that the right user is logged-in
        volunteer = self._get_current_volunteer()
        # Creating a shortcut variable to access records in the model
        Participation = request.env["volunteer.shift.participation"].sudo()
        # Creating a shortcut variable to access records in the model
        Shift = request.env["volunteer.shift"].sudo()
        # Creating a "now" variable for UTC (not server local time)
        now = fields.Datetime.now()
        # Errors and success catching to give the volunteer feedback
        errors, success = {}, {}

        # POST
        if request.httprequest.method == "POST":
            # Register for a shift form handling
            if request.params.get("action") == "register_for_shift":
                # ? Parsing id into an int
                shift_id = int(request.params.get("shift_id"))
                # ? Checking this shift exists
                shift = Shift.browse(shift_id).exists()
                # ? If it exists
                if shift:
                    # Apply register for a shift or error
                    errors, success = self._register_for_shift(volunteer, shift, now)
                # Optional guard
                else:
                    errors[shift_id] = _("This shift no longer exists!")

        # GET

        # Checking that a (confirmed / canceled) part.
        # was never created for this combo (shift-vol)
        my_participations = Participation.search([("volunteer_id", "=", volunteer.id)])
        my_shifts = my_participations.mapped("shift_id").ids

        # Show only shifts available for registration
        # (= upcoming, confirmed, not full, not previously reg.)
        available_shifts = Shift.search(
            [
                ("start_time", ">=", now),
                ("state", "=", "confirmed"),
                ("remaining_slots", ">", 0),
                ("id", "not in", my_shifts),
            ],
            order="start_time asc",
        )

        # Time badge: time remaining before shift (today -> one week)
        time_badge = {}
        for s in available_shifts:
            time_badge[s.id] = self._get_time_before_shift(s.start_time)

        # Values to be passed to this template
        values = {
            "available_shifts": available_shifts,
            # Dict
            "time_badge": time_badge,
            # Portal breadcrumb
            "page_name": "volunteer_shifts",
            "page_title": _("Register for a shift"),
            # Accessibility
            "active_page": "available",
            "no_shifts": _("No available shifts!"),
            # List of available-to-registration shifts
            "my_shifts_list": "available_shifts",
            # Reference for "available shift details" route
            "details_url": "/my/available-shifts",
            "success": success,
            "errors": errors,
        }
        # Rendering the shared shifts list template
        return request.render("volunteer_portal.my_shifts_list", values)

    # * Shift participation detail (ID already is an int in the URL)

    @route(
        [
            "/my/upcoming-shifts/<int:participation_id>",
            "/my/past-shifts/<int:participation_id>",
        ],
        type="http",
        auth="user",
        # header + footer
        website=True,
        methods=["GET", "POST"],
    )
    def my_shift_participation(self, participation_id, **kw):
        """Get connected volunteer's single shift participation."""

        # SECURITY - Checking that the right user is logged-in
        volunteer = self._get_current_volunteer()
        # Checking that this participation belongs to this volunteer
        participation = self._get_own_participation(participation_id, volunteer)
        # Creating a "now" variable for UTC (not server local time)
        now = fields.Datetime.now()
        # Errors and success catching to give the volunteer feedback
        errors, success = {}, {}

        # POST
        if request.httprequest.method == "POST":
            # Cancel participation form handling
            if request.params.get("action") == "cancel_participation":
                # Apply cancel participation success or error
                errors, success = self._cancel_participation(participation, now)

        # Values to be passed to this template
        values = {
            "participation": participation,
            # Easier variable for shared template
            "shift": participation.shift_id,
            # Confirmed / Canceled badge
            "is_confirmed": participation.registration_state == "confirmed",
            # Attendance status badge
            "was_present": participation.attendance_status_id.name,
            # String
            "time_badge": self._get_time_before_shift(participation.shift_start_time),
            "co_shifters": self._get_co_shifters(participation.shift_id, volunteer),
            "upcoming": participation.shift_start_time >= now,
            # Portal breadcrumb
            "page_name": "volunteer_shifts",
            # Accessibility - empty string (page not in nav)
            "active_page": "",
            # "post_url": "/my/upcoming-shifts/#{participation.id}",
            "success": success,
            "errors": errors,
        }
        # Rendering the shared shift details template
        return request.render("volunteer_portal.my_shift_details", values)

    # * Available shift detail (ID already is an int in the URL)

    @route(
        "/my/available-shifts/<int:shift_id>",
        type="http",
        auth="user",
        # header + footer
        website=True,
        methods=["GET", "POST"],
    )
    def my_available_shift(self, shift_id, **kw):
        """Get single shift available for registration."""

        # SECURITY - Checking that the right user is logged-in
        volunteer = self._get_current_volunteer()
        # Creating a shortcut variable to access records in the model
        Shift = request.env["volunteer.shift"].sudo()
        # Creating a "now" variable for UTC (not server local time)
        now = fields.Datetime.now()
        # Errors and success catching to give the volunteer feedback
        errors, success = {}, {}
        # Checking this shift exists here to pass it to values
        shift = Shift.browse(shift_id).exists()
        # If not -> 404
        if not shift:
            raise NotFound()

        # POST
        if request.httprequest.method == "POST":
            # Register for a shift form handling
            if request.params.get("action") == "register_for_shift":
                # Apply register for a shift or error
                errors, success = self._register_for_shift(volunteer, shift, now)

        # Values to be passed to this template
        values = {
            "shift": shift,
            # Falsy value on participation to avoid shared template crash
            "participation": None,
            # String
            "time_badge": self._get_time_before_shift(shift.start_time),
            "co_shifters": self._get_co_shifters(shift, volunteer),
            # Portal breadcrumb
            "page_name": "volunteer_shifts",
            # Accessibility - empty string (page not in nav)
            "active_page": "",
            # "post_url": "/my/available-shifts/#{shift.id}",
            "success": success,
            "errors": errors,
        }
        # Rendering the shared shift details template
        return request.render("volunteer_portal.my_shift_details", values)
