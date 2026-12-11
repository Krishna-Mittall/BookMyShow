"""Give every demo movie the full set of catalogue data: a detailed description, a YouTube trailer and at least two
extra posters.

Safe to run on a live database: it never deletes anything, it only fills what is missing (and replaces the one-line
placeholder description that older seeds created). Real descriptions written in the admin are left untouched.
"""
from django.core.management.base import BaseCommand

from dashboard.demo_text import PLACEHOLDER, describe
from dashboard.management.commands.seed_demo import DEMO_TRAILERS, Command as SeedCommand
from movies.models import Movie, MoviePoster

MIN_EXTRA_POSTERS = 2
CAPTIONS = ['Still', 'Behind the scenes', 'Concept art']


class Command(BaseCommand):
    help = 'Fill every movie with a detailed description, a trailer and at least two extra posters (no deletions).'

    def handle(self, *args, **options):
        poster_maker = SeedCommand()
        described = trailers = posters = 0
        queryset = (Movie.objects.select_related('language').prefetch_related('genres', 'cast_members')
                    .order_by('pk'))
        for index, movie in enumerate(queryset):
            changed = []
            if not movie.description or PLACEHOLDER in movie.description:
                movie.description = describe(movie)
                changed.append('description')
                described += 1
            if not movie.trailer_url:
                movie.trailer_url = DEMO_TRAILERS[index % len(DEMO_TRAILERS)]
                changed.append('trailer_url')
                trailers += 1
            if changed:
                movie.save(update_fields=changed)
            existing = movie.posters.count()
            for p in range(existing, MIN_EXTRA_POSTERS):
                extra = MoviePoster(movie=movie, caption=CAPTIONS[p % len(CAPTIONS)], position=p + 1)
                extra.image.save(f'demo-{movie.pk}-{p}.jpg',
                                 poster_maker.poster(movie.name, movie.pk * 31 + p + 1, (600, 400)), save=False)
                extra.save()
                posters += 1
        self.stdout.write(self.style.SUCCESS(
            f'Descriptions: {described}, trailers: {trailers}, extra posters: {posters}.'))
