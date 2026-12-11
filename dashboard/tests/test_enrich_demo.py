from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from bookmyseat.testing import make_movie
from dashboard.demo_text import PLACEHOLDER
from movies.models import Movie


class EnrichDemoMoviesTests(TestCase):
    def test_fills_missing_data_without_touching_real_descriptions(self):
        thin = make_movie('Thin One', 'Hindi', ['Action'])
        thin.description = f'Thin One: {PLACEHOLDER}. Book seats.'
        thin.save()
        real = make_movie('Real One', 'English', ['Drama'])
        real.description = 'Written by an admin.'
        real.save()

        call_command('enrich_demo_movies', stdout=StringIO())

        thin, real = Movie.objects.get(pk=thin.pk), Movie.objects.get(pk=real.pk)
        self.assertIn('Thin One is a Hindi action', thin.description)
        self.assertGreater(len(thin.description.split('\n\n')), 2)
        self.assertEqual(real.description, 'Written by an admin.')
        for movie in (thin, real):
            self.assertTrue(movie.trailer_embed_url)
            self.assertGreaterEqual(movie.posters.count(), 2)

        call_command('enrich_demo_movies', stdout=StringIO())          # second run changes nothing
        self.assertEqual(Movie.objects.get(pk=thin.pk).posters.count(), 2)
