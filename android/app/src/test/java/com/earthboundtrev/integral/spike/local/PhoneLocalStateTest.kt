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
}