from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import Movie, Review


@receiver([post_save, post_delete], sender=Review)
def refresh_movie_rating(sender, instance, **kwargs):
    """Keep Movie.rating (average) and Movie.rating_count in sync with the reviews."""
    try:
        instance.movie.update_rating()
    except Movie.DoesNotExist:       # the movie itself is being deleted
        pass
