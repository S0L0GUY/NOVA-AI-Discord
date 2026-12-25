"""Tests for how NOVA picks her chess moves."""

import random

import chess
import pytest

from classes.chess_brain import LEVELS, MATE_SOON, Thinker, choose_move


@pytest.mark.parametrize("level", LEVELS)
def test_every_level_takes_a_checkmate(level):
    board = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
    move, score = choose_move(board, level, 2, random.Random(1))
    assert move.uci() == "h5f7" and score >= MATE_SOON


def test_she_takes_a_free_queen():
    board = chess.Board("rnb1kbnr/pppp1ppp/8/4p1q1/3P4/4PN2/PPP2PPP/RNBQKB1R w KQkq - 0 1")
    assert choose_move(board, "normal", 5, random.Random(1))[0].uci() == "f3g5"


def test_she_never_stalemates_when_winning():
    board = chess.Board("7k/8/6K1/8/8/8/8/5Q2 w - - 0 1")
    board.push(choose_move(board, "normal", 2, random.Random(1))[0])
    assert board.is_checkmate()


def test_the_value_stays_right_through_any_kind_of_move():
    """She updates a position's value move by move instead of counting everything again."""
    rng = random.Random(5)
    for _ in range(20):
        board = chess.Board()
        while board.ply() < 120 and (moves := list(board.legal_moves)):
            move, thinker = rng.choice(moves), Thinker(board, 1)
            expected = -(thinker._value(board) + thinker._gain(move))
            board.push(move)
            assert thinker._value(board) == expected, move


def test_running_out_of_time_still_gives_a_legal_move():
    board = chess.Board()
    assert choose_move(board, "hard", 0.05)[0] in board.legal_moves
    assert board == chess.Board()
