{{- define "pal.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "pal.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "pal.selectorLabels" -}}
app.kubernetes.io/name: {{ include "pal.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "pal.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "pal.selectorLabels" . }}
app.kubernetes.io/version: {{ .Values.image.tag | default .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/* Where the mounted Secrets and the state volume are in the container */}}
{{- define "pal.stateDir" -}}/var/lib/pal{{- end }}
{{- define "pal.oidcSecretPath" -}}/run/secrets/pal/oidc/{{ .Values.oidc.key }}{{- end }}
{{- define "pal.sessionKeyPath" -}}/run/secrets/pal/session/{{ .Values.sessionKey.key }}{{- end }}

{{/*
The server file: visitsFile with the auth section's files pointed at the
state volume (unless set) and at the mounted Secrets (when given).
*/}}
{{- define "pal.visitsFile" -}}
{{- $file := deepCopy .Values.visitsFile }}
{{- if hasKey $file "auth" }}
{{- $state := include "pal.stateDir" . }}
{{- $auth := merge (get $file "auth") (dict
    "secret_file" (printf "%s/auth/secret" $state)
    "password_file" (printf "%s/auth/password" $state)
    "users_file" (printf "%s/auth/users.yaml" $state)
    "tokens_file" (printf "%s/auth/tokens.yaml" $state)) }}
{{- if .Values.sessionKey.existingSecret }}
{{- $_ := set $auth "secret_file" (include "pal.sessionKeyPath" .) }}
{{- end }}
{{- if .Values.oidc.existingSecret }}
{{- $oidc := get $auth "oidc" | default dict }}
{{- $_ := set $oidc "client_secret_file" (include "pal.oidcSecretPath" .) }}
{{- $_ := set $auth "oidc" $oidc }}
{{- end }}
{{- if and (eq (toString (get $auth "mode")) "oidc") (not (get (get $auth "oidc" | default dict) "client_secret_file")) }}
{{- fail "auth.mode is oidc: set oidc.existingSecret to the Secret holding the client secret" }}
{{- end }}
{{- $_ := set $file "auth" $auth }}
{{- end }}
{{- toYaml $file }}
{{- end }}
