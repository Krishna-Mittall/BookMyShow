from django.urls import path
from . import views, ticket_views
urlpatterns=[
    path('',views.movie_list,name='movie_list'),
    path('<int:movie_id>/',views.movie_detail,name='movie_detail'),
    path('<int:movie_id>/review/',views.review_save,name='review_save'),
    path('review/<int:review_id>/report/',views.review_report,name='review_report'),
    path('<int:movie_id>/theaters',views.theater_list,name='theater_list'),
    path('theater/<int:show_id>/seats/book/',views.book_seats,name='book_seats'),
    path('theater/<int:show_id>/seats/status/',views.seat_status,name='seat_status'),
    path('ticket/<str:booking_id>/download/',ticket_views.download_ticket,name='download_ticket'),
    path('ticket/verify/<str:token>/',ticket_views.ticket_verify,name='ticket_verify'),
]
