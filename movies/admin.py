from django.contrib import admin, messages
from django.db.models import Count
from django.utils.html import format_html

from .models import (Booking, CastMember, City, Genre, Language, Movie, MoviePoster, RecentlyViewed,
                     Review, ReviewReport, Screen, Seat, Show, Theater)


@admin.register(Genre)
class GenreAdmin(admin.ModelAdmin):
    list_display = ['name']
    search_fields = ['name']


@admin.register(Language)
class LanguageAdmin(admin.ModelAdmin):
    list_display = ['name']
    search_fields = ['name']


@admin.register(CastMember)
class CastMemberAdmin(admin.ModelAdmin):
    list_display = ['name', 'role']
    list_filter = ['role']
    search_fields = ['name']


class MoviePosterInline(admin.TabularInline):
    model = MoviePoster
    extra = 1
    fields = ['image', 'caption', 'position']


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    list_display = ['name', 'language', 'certification', 'duration_display', 'release_date', 'rating', 'rating_count']
    list_filter = ['genres', 'language', 'certification', 'release_date']
    search_fields = ['name', 'description', 'cast_members__name']
    filter_horizontal = ['genres', 'cast_members']
    readonly_fields = ['rating', 'rating_count', 'trailer_preview']
    inlines = [MoviePosterInline]
    fieldsets = [
        (None, {'fields': ['name', 'image', 'description']}),
        ('Details', {'fields': ['genres', 'language', 'certification', 'duration_minutes', 'release_date', 'cast_members']}),
        ('Trailer', {'fields': ['trailer_url', 'trailer_preview']}),
        ('Audience rating (automatic)', {'fields': ['rating', 'rating_count']}),
    ]

    @admin.display(description='Duration')
    def duration_display(self, obj):
        return obj.duration_display

    @admin.display(description='Trailer preview')
    def trailer_preview(self, obj):
        embed = obj.trailer_embed_url if obj.pk else None
        if not embed:
            return 'Save a valid YouTube link to see the preview.'
        return format_html(
            '<iframe width="360" height="203" src="{}" title="Trailer" frameborder="0" '
            'sandbox="allow-scripts allow-same-origin allow-presentation" referrerpolicy="strict-origin-when-cross-origin" '
            'allowfullscreen></iframe>', embed)


@admin.register(City)
class CityAdmin(admin.ModelAdmin):
    list_display = ['name', 'state']
    search_fields = ['name']


class ScreenInline(admin.TabularInline):
    model = Screen
    extra = 1


@admin.register(Theater)
class TheaterAdmin(admin.ModelAdmin):
    list_display = ['name', 'city', 'address']
    list_filter = ['city']
    search_fields = ['name', 'city__name']
    inlines = [ScreenInline]


@admin.register(Screen)
class ScreenAdmin(admin.ModelAdmin):
    list_display = ['name', 'theater', 'screen_format', 'rows', 'seats_per_row']
    list_filter = ['screen_format', 'theater__city']
    search_fields = ['name', 'theater__name']


@admin.register(Show)
class ShowAdmin(admin.ModelAdmin):
    list_display = ['movie', 'theater_name', 'screen', 'start_time', 'price', 'total_seats']
    list_filter = ['screen__theater__city', 'screen__theater', 'movie']
    search_fields = ['movie__name', 'screen__theater__name']
    date_hierarchy = 'start_time'
    list_select_related = ['movie', 'screen', 'screen__theater']
    autocomplete_fields = ['movie']
    # seats are generated from the screen layout when a show is created

    @admin.display(description='Theater', ordering='screen__theater__name')
    def theater_name(self, obj):
        return obj.screen.theater.name


@admin.register(Seat)
class SeatAdmin(admin.ModelAdmin):
    list_display = ['seat_number', 'show', 'status', 'reserved_by', 'reserved_until', 'booking']
    list_filter = ['status']
    search_fields = ['seat_number', 'show__movie__name']
    list_select_related = ['show', 'show__movie', 'reserved_by', 'booking']
    raw_id_fields = ['show', 'booking', 'reserved_by']


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ['booking_id', 'user', 'show', 'seats_display', 'total_amount', 'status',
                    'ticket_email_status', 'booked_at']
    list_filter = ['status', 'ticket_email_status', 'show__screen__theater']
    search_fields = ['booking_id', 'user__username', 'user__email', 'show__movie__name']
    list_select_related = ['user', 'show', 'show__movie', 'show__screen', 'show__screen__theater']
    readonly_fields = ['booking_id', 'booked_at', 'confirmed_at', 'cancelled_at', 'expires_at']
    raw_id_fields = ['user', 'show']
    actions = ['resend_ticket_email']

    @admin.action(description='Resend ticket e-mail (background task)')
    def resend_ticket_email(self, request, queryset):
        from .tasks import queue_ticket_email
        sent = 0
        for booking in queryset.filter(status=Booking.CONFIRMED):
            queue_ticket_email(booking.pk)
            sent += 1
        self.message_user(request, f'Queued {sent} ticket e-mail(s).', messages.SUCCESS)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ['movie', 'user', 'rating', 'is_verified', 'is_hidden', 'report_total', 'created_at']
    list_filter = ['is_hidden', 'is_verified', 'rating']
    search_fields = ['movie__name', 'user__username', 'text']
    list_select_related = ['movie', 'user']
    actions = ['hide_reviews', 'unhide_reviews']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_reports=Count('reports'))

    @admin.display(description='Reports', ordering='_reports')
    def report_total(self, obj):
        return obj._reports

    @admin.action(description='Hide selected reviews (excluded from average)')
    def hide_reviews(self, request, queryset):
        self._set_hidden(request, queryset, True)

    @admin.action(description='Unhide selected reviews')
    def unhide_reviews(self, request, queryset):
        self._set_hidden(request, queryset, False)

    def _set_hidden(self, request, queryset, hidden):
        movies = {review.movie for review in queryset.select_related('movie')}
        count = queryset.update(is_hidden=hidden)
        for movie in movies:
            movie.update_rating()
        self.message_user(request, f'{count} review(s) updated.', messages.SUCCESS)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        obj.movie.update_rating()

    def delete_model(self, request, obj):
        movie = obj.movie
        super().delete_model(request, obj)
        movie.update_rating()


@admin.register(ReviewReport)
class ReviewReportAdmin(admin.ModelAdmin):
    list_display = ['review', 'reporter', 'reason', 'is_resolved', 'created_at']
    list_filter = ['reason', 'is_resolved']
    search_fields = ['review__text', 'reporter__username']
    list_select_related = ['review', 'review__movie', 'reporter']
    raw_id_fields = ['review', 'reporter']
    actions = ['mark_resolved']

    @admin.action(description='Mark selected reports as resolved')
    def mark_resolved(self, request, queryset):
        self.message_user(request, f'{queryset.update(is_resolved=True)} report(s) resolved.', messages.SUCCESS)


@admin.register(RecentlyViewed)
class RecentlyViewedAdmin(admin.ModelAdmin):
    list_display = ['user', 'movie', 'viewed_at']
    raw_id_fields = ['user', 'movie']
