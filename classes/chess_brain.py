"""NOVA's chess brain: picks her moves.

It runs as its own program, once per move, so thinking never slows down her chats
or makes her stutter in a voice call:

    python -m classes.chess_brain <level> <seconds> [the moves so far, like e2e4 e7e5]

It prints the move and how good she thinks her position is, as JSON.
"""

from __future__ import annotations

import json
import random
import sys
import time
from dataclasses import dataclass
from typing import Optional

import chess

MATE = 100_000
# Scores past this mean someone gets checkmated.
MATE_SOON = MATE - 1_000


@dataclass(frozen=True)
class Level:
    """How well she plays: how many moves ahead she looks, and how far off her judgement can be."""

    depth: int
    sloppiness: int  # In hundredths of a pawn.


LEVELS = {"easy": Level(1, 160), "normal": Level(3, 45), "hard": Level(30, 8)}

_VALUES = {chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 330, chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}


def _square_values(rows: str) -> list[int]:
    """Read a table of how good each square is for a piece.

    Args:
        rows (str): 64 numbers the way white sees the board, starting at a8.

    Returns:
        list[int]: The numbers by square for white, starting at a1.
    """
    numbers = [int(number) for number in rows.split()]
    return [numbers[square ^ 56] for square in range(64)]


# The well-known "simplified evaluation function" tables from the Chess Programming Wiki.
_SQUARES = {
    chess.PAWN: _square_values("""
          0   0   0   0   0   0   0   0
         50  50  50  50  50  50  50  50
         10  10  20  30  30  20  10  10
          5   5  10  25  25  10   5   5
          0   0   0  20  20   0   0   0
          5  -5 -10   0   0 -10  -5   5
          5  10  10 -20 -20  10  10   5
          0   0   0   0   0   0   0   0"""),
    chess.KNIGHT: _square_values("""
        -50 -40 -30 -30 -30 -30 -40 -50
        -40 -20   0   0   0   0 -20 -40
        -30   0  10  15  15  10   0 -30
        -30   5  15  20  20  15   5 -30
        -30   0  15  20  20  15   0 -30
        -30   5  10  15  15  10   5 -30
        -40 -20   0   5   5   0 -20 -40
        -50 -40 -30 -30 -30 -30 -40 -50"""),
    chess.BISHOP: _square_values("""
        -20 -10 -10 -10 -10 -10 -10 -20
        -10   0   0   0   0   0   0 -10
        -10   0   5  10  10   5   0 -10
        -10   5   5  10  10   5   5 -10
        -10   0  10  10  10  10   0 -10
        -10  10  10  10  10  10  10 -10
        -10   5   0   0   0   0   5 -10
        -20 -10 -10 -10 -10 -10 -10 -20"""),
    chess.ROOK: _square_values("""
          0   0   0   0   0   0   0   0
          5  10  10  10  10  10  10   5
         -5   0   0   0   0   0   0  -5
         -5   0   0   0   0   0   0  -5
         -5   0   0   0   0   0   0  -5
         -5   0   0   0   0   0   0  -5
         -5   0   0   0   0   0   0  -5
          0   0   0   5   5   0   0   0"""),
    chess.QUEEN: _square_values("""
        -20 -10 -10  -5  -5 -10 -10 -20
        -10   0   0   0   0   0   0 -10
        -10   0   5   5   5   5   0 -10
         -5   0   5   5   5   5   0  -5
          0   0   5   5   5   5   0  -5
        -10   5   5   5   5   5   0 -10
        -10   0   5   0   0   0   0 -10
        -20 -10 -10  -5  -5 -10 -10 -20"""),
    chess.KING: _square_values("""
        -30 -40 -40 -50 -50 -40 -40 -30
        -30 -40 -40 -50 -50 -40 -40 -30
        -30 -40 -40 -50 -50 -40 -40 -30
        -30 -40 -40 -50 -50 -40 -40 -30
        -20 -30 -30 -40 -40 -30 -30 -20
        -10 -20 -20 -20 -20 -20 -20 -10
         20  20   0   0   0   0  20  20
         20  30  10   0   0  10  30  20"""),
}
# With few pieces left, the king should walk to the middle instead of hiding.
_KING_ENDGAME = _square_values("""
        -50 -40 -30 -20 -20 -30 -40 -50
        -30 -20 -10   0   0 -10 -20 -30
        -30 -10  20  30  30  20 -10 -30
        -30 -10  30  40  40  30 -10 -30
        -30 -10  30  40  40  30 -10 -30
        -30 -10  20  30  30  20 -10 -30
        -30 -30   0   0   0   0 -30 -30
        -50 -30 -30 -30 -30 -30 -30 -50""")


class _OutOfTime(Exception):
    """She has to move now."""


class Thinker:
    """Looks for a move in one position."""

    def __init__(self, board: chess.Board, seconds: float):
        """Get ready to think.

        Args:
            board (chess.Board): The position, with her to move.
            seconds (float): How long she may think.
        """
        self.board = board
        self.deadline = time.monotonic() + seconds
        self.positions = 0
        others = board.occupied & ~board.pawns & ~board.kings
        self.squares = {**_SQUARES, chess.KING: _KING_ENDGAME} if others.bit_count() <= 4 else _SQUARES
        # Against a king on its own she has to chase it to the edge, or she'd never find checkmate.
        self.lone_king: Optional[chess.Color] = next(
            (color for color in chess.COLORS if board.occupied_co[color].bit_count() == 1), None
        )

    def best_move(self, level: Level, rng: random.Random) -> tuple[chess.Move, int]:
        """Pick a move, looking further ahead until the time or the level's limit is up.

        Args:
            level (Level): How well to play.
            rng (random.Random): Random number generator, for her mistakes and to vary her games.

        Returns:
            tuple[chess.Move, int]: The move, and how good the position is for her in
            hundredths of a pawn.
        """
        start, value = self.board, self._value(self.board)
        moves = [(move, 0) for move in self._in_order(start, start.legal_moves)]
        # The same for every depth, so she doesn't change her mind for no reason.
        wobble = {move: rng.randint(0, level.sloppiness) for move, _ in moves}
        for depth in range(1, level.depth + 1):
            self.board = start.copy()  # Running out of time leaves it halfway through a line.
            try:
                moves = self._rate_moves([move for move, _ in moves], depth, value, wobble)
            except _OutOfTime:
                break
            if abs(moves[0][1]) >= MATE_SOON:
                break
        return moves[0]

    def _rate_moves(
        self, moves: list[chess.Move], depth: int, value: int, wobble: dict[chess.Move, int]
    ) -> list[tuple[chess.Move, int]]:
        """Score every move she can make now.

        Args:
            moves (list[chess.Move]): The moves, most promising first.
            depth (int): How many moves ahead to look.
            value (int): The position's value for her now.
            wobble (dict[chess.Move, int]): How much she overrates each move.

        Returns:
            list[tuple[chess.Move, int]]: The moves with their scores, the one she likes most first.
        """
        most = max(wobble.values())
        best, rated = -MATE * 2, []
        for move in moves:
            # Moves too bad to be picked even when she overrates them don't need an exact score.
            score = self._try(move, depth, best - most - 1, MATE * 2, value, 0)
            best = max(best, score)
            rated.append((move, score))
        # Overrating never turns a win into something else, or the other way around.
        return sorted(rated, key=lambda item: item[1] + (wobble[item[0]] if abs(item[1]) < MATE_SOON else 0), reverse=True)

    def _try(self, move: chess.Move, depth: int, alpha: int, beta: int, value: int, ply: int) -> int:
        """Score one move by playing it and looking at the answers.

        Args:
            move (chess.Move): The move.
            depth (int): How many moves ahead to look, counting this one.
            alpha (int): Scores up to this don't matter.
            beta (int): Scores from this on don't matter.
            value (int): The position's value for whoever plays the move.
            ply (int): How many moves this is from the real position.

        Returns:
            int: The score for whoever plays the move.
        """
        value += self._gain(move)
        self.board.push(move)
        score = -self._search(depth - 1, -beta, -alpha, -value, ply + 1)
        self.board.pop()
        return score

    def _search(self, depth: int, alpha: int, beta: int, value: int, ply: int) -> int:
        """Score a position by looking ahead (alpha-beta search).

        Args:
            depth (int): How many more moves to look ahead.
            alpha (int): Scores up to this don't matter.
            beta (int): Scores from this on don't matter.
            value (int): The position's value for whoever is to move.
            ply (int): How many moves this is from the real position.

        Returns:
            int: The score for whoever is to move.
        """
        board = self.board
        self.positions += 1
        if self.positions % 128 == 0 and time.monotonic() > self.deadline:
            raise _OutOfTime
        if board.halfmove_clock >= 4 and (board.halfmove_clock >= 100 or board.is_repetition(2)):
            return 0  # A draw, or going round in circles.
        check = board.is_check()
        if depth <= 0 and not (check and ply < 12):
            return self._captures(alpha, beta, value)

        best = -MATE * 2
        for move in self._in_order(board, board.legal_moves):
            best = max(best, self._try(move, depth, max(alpha, best), beta, value, ply))
            if best >= beta:
                break
        if best == -MATE * 2:  # No legal moves.
            return ply - MATE if check else 0  # Sooner checkmates count more.
        return best

    def _captures(self, alpha: int, beta: int, value: int) -> int:
        """Score a position once the captures are over, so she doesn't stop looking halfway through a trade.

        Args:
            alpha (int): Scores up to this don't matter.
            beta (int): Scores from this on don't matter.
            value (int): The position's value for whoever is to move.

        Returns:
            int: The score for whoever is to move.
        """
        board = self.board
        self.positions += 1
        if self.positions % 128 == 0 and time.monotonic() > self.deadline:
            raise _OutOfTime
        if self.lone_king is not None:
            if not any(board.legal_moves):
                return 0  # Stalemate (checkmate is found before it gets here).
            value += self._chase()
        best = value
        for move in self._in_order(board, board.generate_legal_captures()):
            if best >= beta:
                break
            gain = self._gain(move)
            board.push(move)
            best = max(best, -self._captures(-beta, -max(alpha, best), -(value + gain)))
            board.pop()
        return best

    def _in_order(self, board: chess.Board, moves) -> list[chess.Move]:
        """Put the most promising moves first, which makes the search much faster.

        Args:
            board (chess.Board): The position.
            moves (Iterable[chess.Move]): The moves.

        Returns:
            list[chess.Move]: Big captures by small pieces and promotions first.
        """

        def promise(move: chess.Move) -> int:
            """Guess how good a move is without looking ahead."""
            taken, piece = board.piece_type_at(move.to_square), board.piece_type_at(move.from_square) or chess.PAWN
            capture = 10 * _VALUES[taken] - _VALUES[piece] + 1_000 if taken else 0
            return capture + (_VALUES[move.promotion] * 10 if move.promotion else 0) + self._gain(move)

        return sorted(moves, key=promise, reverse=True)

    def _gain(self, move: chess.Move) -> int:
        """Return how much a move improves the position's value for whoever plays it.

        Args:
            move (chess.Move): A move that hasn't been played yet.

        Returns:
            int: The gain in hundredths of a pawn.
        """
        board, white = self.board, self.board.turn
        piece = board.piece_type_at(move.from_square) or chess.PAWN
        placed = move.promotion or piece
        gain = self._worth(placed, move.to_square, white) - self._worth(piece, move.from_square, white)
        taken = board.piece_type_at(move.to_square)
        if taken:
            gain += self._worth(taken, move.to_square, not white)
        elif piece == chess.PAWN and move.to_square == board.ep_square:
            gain += self._worth(chess.PAWN, move.to_square + (-8 if white else 8), not white)
        elif piece == chess.KING and abs(move.to_square - move.from_square) == 2:  # Castling moves a rook too.
            kingside = move.to_square > move.from_square
            corner = move.to_square + (1 if kingside else -2)
            landing = move.to_square + (-1 if kingside else 1)
            gain += self._worth(chess.ROOK, landing, white) - self._worth(chess.ROOK, corner, white)
        return gain

    def _worth(self, piece: chess.PieceType, square: chess.Square, white: chess.Color) -> int:
        """Return what a piece is worth on a square.

        Args:
            piece (chess.PieceType): The kind of piece.
            square (chess.Square): Where it is.
            white (chess.Color): Whose it is.

        Returns:
            int: Its worth in hundredths of a pawn.
        """
        return _VALUES[piece] + self.squares[piece][square if white else square ^ 56]

    def _value(self, board: chess.Board) -> int:
        """Return a position's value from scratch.

        Args:
            board (chess.Board): The position.

        Returns:
            int: The value for whoever is to move.
        """
        return sum(
            self._worth(piece.piece_type, square, piece.color) * (1 if piece.color == board.turn else -1)
            for square, piece in board.piece_map().items()
        )

    def _chase(self) -> int:
        """Reward pushing a lone king to the edge and walking the other king up to it.

        Returns:
            int: The reward for whoever is to move.
        """
        assert self.lone_king is not None
        hunted, hunter = self.board.king(self.lone_king), self.board.king(not self.lone_king)
        if hunted is None or hunter is None:
            return 0
        file, rank = chess.square_file(hunted), chess.square_rank(hunted)
        from_middle = max(3 - file, file - 4) + max(3 - rank, rank - 4)
        reward = 15 * from_middle - 6 * chess.square_manhattan_distance(hunted, hunter)
        return -reward if self.board.turn == self.lone_king else reward


def choose_move(board: chess.Board, level: str, seconds: float, rng: Optional[random.Random] = None) -> tuple[chess.Move, int]:
    """Pick NOVA's next move.

    Args:
        board (chess.Board): The position, with her to move and at least one legal move.
        level (str): A name from LEVELS.
        seconds (float): The longest she may think.
        rng (Optional[random.Random]): Random number generator; pass a seeded one in tests.

    Returns:
        tuple[chess.Move, int]: The move, and how good she thinks the position is
        for her, in hundredths of a pawn.
    """
    return Thinker(board, seconds).best_move(LEVELS[level], rng or random.Random())


def main(args: list[str]) -> None:
    """Pick a move for the game on the command line and print it.

    Args:
        args (list[str]): The level, the seconds to think, and the moves so far.
    """
    level, seconds, *moves = args
    board = chess.Board()
    for move in moves:
        board.push_uci(move)
    chosen, score = choose_move(board, level, float(seconds))
    print(json.dumps({"move": chosen.uci(), "score": score}))


if __name__ == "__main__":
    main(sys.argv[1:])
