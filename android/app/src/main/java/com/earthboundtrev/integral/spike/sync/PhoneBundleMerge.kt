package com.earthboundtrev.integral.spike.sync

import com.earthboundtrev.integral.spike.local.LocalDayEntry
import com.earthboundtrev.integral.spike.local.LocalExercise
import com.earthboundtrev.integral.spike.local.LocalTodo
import com.earthboundtrev.integral.spike.local.LocalWorkoutSession
import com.earthboundtrev.integral.spike.local.LocalWorkoutSet
import com.earthboundtrev.integral.spike.local.PhoneLocalState

data class MergeSummary(
    val dayEntriesAdded: Int,
    val todosAdded: Int,
    val workoutsAdded: Int,
    val needsDesktopReview: Boolean,
)

/**
 * Minimal phone-side merge: union by stable ids; day entries prefer incoming when newer export.
 * Full kept-both / three-way merge stays on desktop (#386 engine).
 */
object PhoneBundleMerge {
    fun applyIncoming(state: PhoneLocalState, bundle: SyncBundle): MergeSummary {
        var dayAdded = 0
        var todoAdded = 0
        var workoutAdded = 0

        bundle.dayEntries.forEach { incoming ->
            val existing = state.dayEntryFor(incoming.date, incoming.category)
            if (existing == null) {
                state.dayEntries.add(
                    LocalDayEntry(incoming.date, incoming.category, incoming.rating, incoming.notes),
                )
                dayAdded++
            } else if (incoming.rating > existing.rating) {
                state.dayEntries.remove(existing)
                state.dayEntries.add(
                    LocalDayEntry(incoming.date, incoming.category, incoming.rating, incoming.notes),
                )
                dayAdded++
            } else if (incoming.rating == existing.rating && incoming.notes.isNotBlank() && existing.notes.isBlank()) {
                state.dayEntries.remove(existing)
                state.dayEntries.add(
                    LocalDayEntry(existing.date, existing.category, existing.rating, incoming.notes),
                )
                dayAdded++
            }
        }

        val todoIds = state.todos.map { it.id }.toSet()
        bundle.todos.forEach { t ->
            if (t.id !in todoIds) {
                state.todos.add(
                    LocalTodo(
                        id = t.id,
                        text = t.title,
                        done = t.completed,
                        workDate = t.workDate.ifBlank { state.todayIso() },
                        category = t.category,
                        completedAt = t.completedAt,
                    ),
                )
                todoAdded++
            }
        }

        val sessionIds = state.workoutSessions.map { it.id }.toSet()
        bundle.workoutSessions.forEach { s ->
            if (s.id !in sessionIds) {
                state.workoutSessions.add(
                    LocalWorkoutSession(
                        id = s.id,
                        date = s.startedAt.take(10).ifBlank { s.startedAt },
                        createdAt = s.startedAt,
                    ),
                )
                workoutAdded++
            }
        }

        val setIds = state.workoutSets.map { it.id }.toSet()
        bundle.workoutSets.forEach { g ->
            val id = g.id.ifBlank { "${g.sessionId}:${g.exerciseId}" }
            if (id !in setIds && g.sessionId.isNotBlank()) {
                state.workoutSets.add(
                    LocalWorkoutSet(
                        id = id,
                        sessionId = g.sessionId,
                        exerciseId = g.exerciseId,
                        sets = g.sets,
                        reps = g.reps,
                        createdAt = bundle.exportedAt,
                    ),
                )
                workoutAdded++
            }
        }

        val exIds = state.exercises.map { it.id }.toSet()
        bundle.exercises.forEach { ex ->
            if (ex.id !in exIds) {
                state.exercises.add(LocalExercise(ex.id, ex.name))
            }
        }
        state.ensureDefaultExercise()

        val needsDesktop = bundle.exporterDeviceId != state.deviceId &&
            (dayAdded > 0 || todoAdded > 0 || workoutAdded > 0)
        return MergeSummary(dayAdded, todoAdded, workoutAdded, needsDesktop)
    }
}