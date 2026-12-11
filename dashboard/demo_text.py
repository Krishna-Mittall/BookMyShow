"""Placeholder text helpers shared by the demo seed commands."""

PLACEHOLDER = 'a demo film created for BookMySeat'


def describe(movie):
    """A multi-paragraph synopsis built from the movie's own data (genres, language, cast, runtime)."""
    genres = [g.name for g in movie.genres.all()]
    genre_text = ' and '.join(genres[:2]).lower() if genres else 'drama'
    cast = [c.name for c in movie.cast_members.all()]
    language = movie.language.name if movie.language else 'its original language'
    lead = (f"{movie.name} is a {language} {genre_text} that follows a group of strangers whose lives collide over one "
            f"unforgettable week. What begins as an ordinary journey turns into a story about trust, ambition and the "
            f"choices that define us.")
    cast_line = (f" The film stars {', '.join(cast[:3])}{' and ' + cast[3] if len(cast) > 3 else ''}, supported by a "
                 f"strong ensemble." if cast else '')
    body = (f"Running {movie.duration_display}, it balances big emotional moments with lighter, human scenes, and is "
            f"rated {movie.certification} ({movie.get_certification_display()}).{cast_line}")
    close = ("Book your seats, pick the show that suits you and watch it on the big screen. After the show you can rate "
             "and review the film as a verified viewer.")
    return f'{lead}\n\n{body}\n\n{close}'
