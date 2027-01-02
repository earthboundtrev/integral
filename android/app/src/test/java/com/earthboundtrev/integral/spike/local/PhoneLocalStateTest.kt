package com.earthboundtrev.integral.spike.local

import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.LocalDate
import java.time.ZoneId

class PhoneLocalStateTest {
    @Test
    fun openCaptureTodos_includesOverdueOpenItems() {
        val state = PhoneLocalState.emptyNew()
        val today = LocalDate.now(ZoneId.systemDefault()).toString()
        val yesterday = LocalDate.now(ZoneId.systemDefault()).minusDays(1).toString()
        state.todos.add(
            LocalTodo(id = "a", text = "yesterday", done = false, workDate = yesterday, category = ""),
        )
        state.todos.add(
            LocalTodo(id = "b", text = "today", done = false, workDate = today, category = ""),
        )
        state.todos.add(
            LocalTodo(id = "c", text = "done", done = true, workDate = yesterday, category = ""),
        )
        state.todos.add(
            LocalTodo(
                id = "d",
                text = "tomorrow",
                done = false,
                workDate = LocalDate.now(ZoneId.systemDefault()).plusDays(1).toString(),
                category = "",
            ),
        )
        val open = state.openCaptureTodos()
        assertEquals(listOf("a", "b"), open.map { it.id })
    }

    @Test
    fun hasLoggedOnLocalDate_captureFinishedTodoWorkoutAndRating() {
        val state = PhoneLocalState.emptyNew()
        val today = LocalDate.now(ZoneId.systemDefault()).toString()
        assertEquals(false, state.hasLoggedOnLocalDate(today))

        state.addCaptureTodo("hello", today, "")
        assertEquals(true, state.hasLoggedOnLocalDate(today))

        val empty = PhoneLocalState.emptyNew()
        empty.saveDayRating(today, "Body & Presence", 8, "")
        assertEquals(true, empty.hasLoggedOnLocalDate(today))

        val workoutOnly = PhoneLocalState.emptyNew()
        workoutOnly.saveWorkout(5)
        assertEquals(true, workoutOnly.hasLoggedOnLocalDate(today))

        val yesterday = LocalDate.now(ZoneId.systemDefault()).minusDays(1).toString()
        val repeatOnly = PhoneLocalState.emptyNew()
        repeatOnly.workoutSessions.add(
            LocalWorkoutSession(id = "ws-old", date = yesterday, createdAt = "2026-01-01T12:00:00Z"),
        )
        repeatOnly.workoutSets.add(
            LocalWorkoutSet(
                id = "set-old",
                sessionId = "ws-old",
                exerciseId = "ex",
                sets = 1,
                reps = 3,
                createdAt = "2026-01-01T12:00:00Z",
            ),
        )
        repeatOnly.repeatLastSession()
        assertEquals(false, repeatOnly.hasLoggedOnLocalDate(today))
    }

    @Test
    fun hasLoggedOnLocalDate_blankWorkDateCountsOnlyForToday() {
        val state = PhoneLocalState.emptyNew()
        val today = LocalDate.now(ZoneId.systemDefault()).toString()
        val yesterday = LocalDate.now(ZoneId.systemDefault()).minusDays(1).toString()
        state.todos.add(
            LocalTodo(id = "open-blank", text = "legacy", done = false, workDate = "", category = ""),
        )
        assertEquals(true, state.hasLoggedOnLocalDate(today))
        assertEquals(false, state.hasLoggedOnLocalDate(yesterday))
    }

    @Test
    fun repeatLastSession_keepsImportedExerciseId() {
        val state = PhoneLocalState.emptyNew()
        val importedId = "desktop-cc-pullup-id"
        state.workoutSets.add(
            LocalWorkoutSet(
                id = "s1",
                sessionId = "ws1",
                exerciseId = importedId,
                sets = 1,
                reps = 5,
                createdAt = "2026-01-02T12:00:00Z",
            ),
        )
        state.workoutSessions.add(
            LocalWorkoutSession(id = "ws1", date = "2026-01-02", createdAt = "2026-01-02T12:00:00Z"),
        )
        assertEquals(null, state.repeatLastSession())
        assertEquals(importedId, state.lastWorkoutExerciseId)
        assertEquals(5, state.lastWorkoutReps)
    }
}