# 5 · Pendientes

*Actualizado: 4 oct 2026*

## Probar ya

- [ ] Correr `Crear_exe.bat` con el código de `bb542e2` y pulsar «Reescribir guiones».
- [ ] Confirmar en Registro que glm devuelve guiones (no «por reglas»). Si falla, anotar el error que muestra.
- [ ] Ver la nota del crítico real (con glm) en cada reel y si sus correcciones mejoran el guion.
- [ ] Generar la voz Nandez en CapCut y comprobar que cubre el reel de punta a punta.
- [ ] Verificar el reproductor con los `.MOV` del iPhone dentro del `.exe`.

## Material que falta grabar

- [ ] **Nueva sesión de grabación (usar `docs/checklist-grabacion.md`)**: prioritario «Reacciones reales» con la toma del cliente probando (cierra el bucle del gancho). KZ Castor Pro y KZ Saga siguen con menos de 35 s de tomas buenas.
- [ ] Entregas en moto: pocas tomas; "Entregas" y "Así compras" quedan cortos.
- [ ] Intercomunicador Y12 Pro: casi ninguna toma pasa el mínimo de calidad.

## Probar del código nuevo (29 nov 2026)

- [ ] Anotar las vistas del siguiente reel publicado en el bloque «Vistas» del Guion y confirmar que «Ya gustaron» sube al prompt.
- [ ] Exportar un reel con el ritmo encendido (predeterminado) y ver que los jump cuts con zoom se ven bien; si molestan, `"ritmo": false` en `studio_config.json`.
- [ ] Verificar que «Sugerir ganchos» propone el gancho de reel26-C primero en «Reacciones reales».
- [ ] Probar «Editor fino (Studio)» con una escena real y, una vez, con Node sin conexión (el render tiene que seguir).

## Mejoras posibles

- [ ] Generar la voz en off fuera de CapCut (TTS local) para no hacer el paso manual de Nandez.
- [ ] Marcar como "audio original" automáticamente los clips con habla clave (hoy lo decide el modelo o el usuario).
- [ ] Que «Crear borradores» salte los reels descartados por el crítico (hoy crea todos y solo avisa).
- [ ] Tarjetas o fondos de producto automáticos cuando la transcripción nombra un producto (como en reel_real_03).
- [ ] Probar `Crear_exe.bat` con faster-whisper y pyCapCut en una PC limpia.
- [ ] Publicar el repo en GitHub (no tiene remoto todavía).
