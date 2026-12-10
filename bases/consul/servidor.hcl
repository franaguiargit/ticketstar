# Configuración común de los 3 servidores de Consul (el nombre y la IP de cada uno van en
# docker-compose.yml). Con 3 servidores, Raft sigue andando si se cae uno (mayoría 2 de 3).
datacenter       = "dc1"
server           = true
bootstrap_expect = 3
client_addr      = "0.0.0.0"
log_level        = "warn"

# La API solo por HTTPS (8501); el DNS (8600) lo usa el gateway para encontrar los servicios
ports {
  http     = -1
  https    = 8501
  dns      = 8600
  serf_wan = -1
  grpc     = -1
  grpc_tls = -1
}

# Detectar rápido que se cayó el líder y elegir otro (el valor por defecto, 5, es para redes lentas)
performance {
  raft_multiplier = 1
}

# Los chequeos de salud a los servicios (HTTPS) se verifican con nuestra CA
enable_agent_tls_for_checks = true
tls {
  defaults {
    ca_file         = "/certs/ca.crt"
    cert_file       = "/certs/consul.crt"
    key_file        = "/certs/consul.key"
    verify_incoming = false
    verify_outgoing = true
  }
  internal_rpc {
    verify_server_hostname = true
  }
}

ui_config {
  enabled = true
}
